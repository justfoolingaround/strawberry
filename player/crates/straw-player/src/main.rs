//! Straw Player: a media node for Discord voice and Go Live.
//!
//! For now it is the device survey: `straw-player diag survey` measures this
//! machine and writes the same `device.json` the Python client writes.

use std::io::Write;
use std::path::{Path, PathBuf};
use std::sync::Arc;
use std::sync::atomic::{AtomicBool, Ordering};
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use anyhow::{Context, Result};
use clap::{Parser, Subcommand};
use indicatif::{ProgressBar, ProgressDrawTarget, ProgressStyle};
use serde::{Deserialize, Serialize};
use straw_av::decode::{ThreadType, Threads};
use straw_diag::bench::{Bench, Sink};
use straw_diag::constants::{JOB_TIMEOUT, default_bitrate};
use straw_diag::supervise::{Worker, run_job};
use straw_diag::survey::survey;
use straw_diag::{Event, ProbeJob, ProbeResult, ProbeStatus, Progress, Stage, Survey, work};
use tracing_subscriber::fmt::MakeWriter;

#[derive(Parser)]
#[command(name = "straw-player", version, about = "Straw Player: a media node for Discord voice and Go Live")]
struct Cli {
    #[command(subcommand)]
    command: Command,
}

#[derive(Subcommand)]
enum Command {
    /// Measure this device.
    #[command(subcommand)]
    Diag(Diag),
    /// Serve clients: they say what to play, and it goes to Discord.
    Serve(Serve),
    /// Let another client use a node: adds it to the node's list and prints its token, which
    /// is kept nowhere else. The node reads the list when it starts.
    AddClient(AddClient),
}

#[derive(clap::Args)]
struct Serve {
    /// Where to listen. Beyond this machine, give a certificate too.
    #[arg(long, default_value = "127.0.0.1:2339", conflicts_with = "port")]
    bind: std::net::SocketAddr,
    /// Listen on this port of this machine instead (how a client starts its own player).
    #[arg(long)]
    port: Option<u16>,
    /// The clients that may use the node (see `add-client`). `$STRAW_TOKEN` is one more
    /// client's token, with every right and no limits.
    #[arg(long)]
    clients: Option<PathBuf>,
    /// The certificate to serve TLS with (PEM, followed by those that vouch for it).
    #[arg(long, requires = "tls_key")]
    tls_cert: Option<PathBuf>,
    /// The certificate's private key (PEM).
    #[arg(long, requires = "tls_cert")]
    tls_key: Option<PathBuf>,
    /// Listen beyond this machine without TLS: a proxy or VPN in front protects the
    /// connection. Without one, tokens and Discord credentials cross in plain text.
    #[arg(long)]
    behind_proxy: bool,
    /// A folder whose files may be played (repeatable). Without any, only addresses are.
    #[arg(long = "media-root")]
    media_roots: Vec<PathBuf>,
    /// Streams let in together, as a share of what the survey measured this machine to carry;
    /// 0 never refuses one.
    #[arg(long, default_value_t = 1.0)]
    capacity: f64,
    /// Seconds sessions may go on for when the node is asked to stop. A second signal stops
    /// it at once.
    #[arg(long, default_value_t = 30.0)]
    drain_seconds: f64,
    /// A device survey: its H.264 encoder is used, and its measurements say how many streams
    /// fit; unset: `$STRAW_SURVEY`.
    #[arg(long)]
    survey: Option<PathBuf>,
    /// Use this H.264 encoder instead (`software`, `h264_v4l2m2m`, `h264_nvenc`, ...).
    #[arg(long)]
    h264_encoder: Option<String>,
    /// Stop when standard input closes: whoever holds its other end is gone.
    #[arg(long)]
    until_stdin_closes: bool,
}

#[derive(clap::Args)]
struct AddClient {
    /// The client's name, for the logs.
    name: String,
    /// The node's list of clients; made if there is none.
    #[arg(long)]
    clients: PathBuf,
    /// Sessions it may have at once; unset: any number.
    #[arg(long)]
    sessions: Option<u32>,
    /// Sessions with a picture it may have at once; unset: any number.
    #[arg(long)]
    streams: Option<u32>,
    /// It may play files of the node's media folders.
    #[arg(long)]
    local_files: bool,
    /// It may drain the node.
    #[arg(long)]
    operator: bool,
}

/// Libraries that log raw request headers (the password) at TRACE: capped at
/// INFO whatever `RUST_LOG` asks for.
const HEADER_LOGGERS: &str = "hyper=info,hyper_util=info,h2=info,tungstenite=info,tokio_tungstenite=info,axum=info";

/// The environment's own client: whoever started the node.
const OWNER: &str = "owner";

fn clients(list: Option<&Path>) -> Result<Vec<straw_node::ClientSpec>> {
    let mut clients = list.map_or_else(|| Ok(Vec::new()), straw_node::read_clients)?;
    if let Some(token) = std::env::var("STRAW_TOKEN").ok().filter(|t| !t.is_empty()) {
        clients.push(straw_node::ClientSpec::new(OWNER, &token).trusted());
    }
    anyhow::ensure!(!clients.is_empty(), "nobody could use the node: give --clients or set STRAW_TOKEN");
    Ok(clients)
}

fn seconds(number: f64, name: &str) -> Result<Duration> {
    Duration::try_from_secs_f64(number).map_err(|_| anyhow::anyhow!("{name} cannot be {number}"))
}

fn serve(asked: Serve) -> Result<()> {
    anyhow::ensure!(asked.capacity >= 0.0 && asked.capacity.is_finite(), "--capacity cannot be {}", asked.capacity);
    let mut config = straw_node::NodeConfig::new(clients(asked.clients.as_deref())?, env!("CARGO_PKG_VERSION"));
    config.bind = asked.port.map_or(asked.bind, |port| (std::net::Ipv4Addr::LOCALHOST, port).into());
    config.tls = asked.tls_cert.zip(asked.tls_key).map(|(certificate, key)| straw_node::Tls { certificate, key });
    config.behind_proxy = asked.behind_proxy;
    config.media_roots = asked.media_roots;
    config.capacity = (asked.capacity > 0.0).then_some(asked.capacity);
    config.drain_time = seconds(asked.drain_seconds, "--drain-seconds")?;
    straw_av::quiet_logs();
    let survey = asked.survey.or_else(|| std::env::var_os("STRAW_SURVEY").map(PathBuf::from));
    let mut routes = straw_host::Routes::from_survey(survey.as_deref());
    if let Some(encoder) = &asked.h264_encoder {
        anyhow::ensure!(
            encoder == straw_av::SOFTWARE || straw_av::codec::has_encoder(encoder),
            "this FFmpeg has no encoder {encoder}"
        );
        routes = routes.with_h264(encoder);
    }
    tracing::info!(h264 = %routes.encoder(straw_media::Codec::H264), decoder = routes.decoder(), "routes");
    let runtime = tokio::runtime::Runtime::new().context("start the runtime")?;
    runtime.block_on(async move {
        let stop = straw_node::Stop::new();
        tokio::spawn(stop_on_signals(stop.clone()));
        if asked.until_stdin_closes {
            let now = stop.now.clone();
            when_stdin_closes(move || now.cancel());
        }
        let engine = std::sync::Arc::new(straw_host::Host::new(routes));
        straw_node::Node::new(config).serve(engine, stop).await.context("serve")
    })
}

/// The first signal drains the node, the second stops it.
async fn stop_on_signals(stop: straw_node::Stop) {
    use tokio::signal::unix::{SignalKind, signal};
    let (Ok(mut interrupt), Ok(mut terminate)) = (signal(SignalKind::interrupt()), signal(SignalKind::terminate()))
    else {
        tracing::error!("signals cannot be heard");
        return;
    };
    for step in [&stop.drain, &stop.now] {
        tokio::select! {
            _ = interrupt.recv() => {}
            _ = terminate.recv() => {}
        }
        tracing::info!("asked to stop");
        step.cancel();
    }
}

fn add_client(asked: AddClient) -> Result<()> {
    let token = straw_node::new_token();
    let mut client = straw_node::ClientSpec::new(asked.name, &token);
    client.sessions = asked.sessions;
    client.streams = asked.streams;
    client.local_files = asked.local_files;
    client.operator = asked.operator;
    straw_node::add_client(&asked.clients, client)?;
    println!("{token}");
    Ok(())
}

/// Run `stop` once whoever holds the other end of standard input closes it, or dies.
fn when_stdin_closes(stop: impl FnOnce() + Send + 'static) {
    // A thread of its own: the read blocks for as long as the process runs.
    std::thread::spawn(move || {
        drop(std::io::copy(&mut std::io::stdin().lock(), &mut std::io::sink()));
        tracing::info!("standard input closed; stopping");
        stop();
    });
}

#[derive(Subcommand)]
enum Diag {
    /// Survey every decoder and encoder; JSON lines on stdout, progress then the survey.
    Survey {
        /// Also write the survey here, replacing the file in one step.
        #[arg(long)]
        out: Option<PathBuf>,
        /// The stream's bitrates: a JSON list of {width, height, fps, bitrate}.
        #[arg(long)]
        bitrates: Option<String>,
        /// Seconds a single probe may take before it is killed.
        #[arg(long, default_value_t = JOB_TIMEOUT.as_secs())]
        timeout: u64,
        /// Give up after the probe in hand when standard input closes.
        #[arg(long)]
        until_stdin_closes: bool,
    },
    /// Run one probe (the survey runs each in a child like this); prints its result.
    Probe {
        /// The job, as JSON.
        job: String,
    },
    /// Copy memory at a set rate through a set working set, to run beside an
    /// experiment; prints one JSON line at the end.
    Load {
        /// MiB per second across all threads; 0 for as fast as possible.
        #[arg(long, default_value_t = 0.0)]
        rate_mib_s: f64,
        /// Working set per thread, KiB (far above the 1 MiB L2 to load memory).
        #[arg(long, default_value_t = 65536)]
        working_set_kib: usize,
        /// Seconds to run.
        #[arg(long, default_value_t = 20.0)]
        seconds: f64,
        /// Copying threads.
        #[arg(long, default_value_t = 1)]
        threads: usize,
    },
    /// Take a route apart: decode a clip in software and stop at one stage,
    /// timing each stage and thread; prints one JSON line. One run per process.
    Bench {
        /// The clip to decode.
        clip: String,
        /// Where to stop.
        #[arg(long, value_enum, default_value_t = BenchSink::Release)]
        sink: BenchSink,
        /// Decoder threads, 0 for FFmpeg's choice.
        #[arg(long, default_value_t = 0)]
        threads: u32,
        /// How the decoder threads split the work.
        #[arg(long, value_enum, default_value_t = BenchThreads::Any)]
        thread_type: BenchThreads,
        /// The encoder, for the encoding sinks.
        #[arg(long, default_value = "h264_v4l2m2m")]
        encoder: String,
        /// Pictures to put through.
        #[arg(long, default_value_t = 1200)]
        pictures: u32,
        /// For the sinks that decode up front: different pictures to hold, sent
        /// in turn (0: every one different).
        #[arg(long, default_value_t = 0)]
        distinct: u32,
        /// Hand pictures on at the clip's rate instead of flat out.
        #[arg(long)]
        paced: bool,
        /// Pictures in flight between threads.
        #[arg(long, default_value_t = 4)]
        depth: usize,
        /// A further software decoder option, `name=value` (repeatable).
        #[arg(long = "decoder-option")]
        decoder_options: Vec<String>,
        /// The DMA heap, for the dma sinks.
        #[arg(long, default_value = "/dev/dma_heap/linux,cma")]
        heap: String,
        /// DMA buffers lent at most.
        #[arg(long, default_value_t = 64)]
        pool_cap: usize,
        /// Write the encoded stream here, to check it.
        #[arg(long)]
        out: Option<String>,
    },
}

/// Where a bench run stops (see `straw_diag::bench::Sink`).
#[derive(Clone, Copy, clap::ValueEnum)]
enum BenchSink {
    Release,
    Handoff,
    Copy,
    Encode,
    EncodeFused,
    Pictures,
    DmaCopy,
    DmaDecode,
    DmaCopyEncode,
    DmaEncode,
    DmaPictures,
}

/// How a bench run's decoder threads split the work.
#[derive(Clone, Copy, clap::ValueEnum)]
enum BenchThreads {
    Any,
    Frame,
    Slice,
}

/// One row of the stream's bitrate table.
#[derive(Deserialize)]
struct BitrateRow {
    width: i32,
    height: i32,
    fps: i32,
    bitrate: i64,
}

/// A line of the survey's output. `done` of at most `total` probes: `total`
/// shrinks as results rule probes out.
#[derive(Serialize)]
#[serde(tag = "type", rename_all = "lowercase")]
enum Line<'a> {
    /// A probe is starting.
    Started { stage: Stage, done: usize, total: usize, job: &'a ProbeJob },
    /// A probe finished.
    Progress { stage: Stage, done: usize, total: usize, result: &'a ProbeResult },
    /// The survey.
    Survey { survey: &'a Survey },
}

/// Log lines written around the progress bar rather than through it.
#[derive(Clone)]
struct AroundBar(ProgressBar);

/// One log line, held until it is whole.
struct BarLine(ProgressBar, Vec<u8>);

impl<'a> MakeWriter<'a> for AroundBar {
    type Writer = BarLine;

    fn make_writer(&'a self) -> BarLine {
        BarLine(self.0.clone(), Vec::new())
    }
}

impl Write for BarLine {
    fn write(&mut self, bytes: &[u8]) -> std::io::Result<usize> {
        self.1.extend_from_slice(bytes);
        Ok(bytes.len())
    }

    fn flush(&mut self) -> std::io::Result<()> {
        Ok(())
    }
}

impl Drop for BarLine {
    fn drop(&mut self) {
        let text = std::mem::take(&mut self.1);
        // A log line that cannot be written has nowhere else to go.
        self.0.suspend(|| drop(std::io::stderr().write_all(&text)));
    }
}

/// The progress bar for a terminal; hidden when stderr is not one.
fn progress_bar() -> ProgressBar {
    let bar = ProgressBar::with_draw_target(Some(0), ProgressDrawTarget::stderr());
    let style = ProgressStyle::with_template("{spinner} [{elapsed_precise}] [{bar:30}] {pos}/{len} {wide_msg}")
        .expect("a valid template")
        .progress_chars("=> ");
    bar.set_style(style);
    bar.enable_steady_tick(Duration::from_millis(200));
    bar
}

/// One finished probe, in a line for people.
fn said(result: &ProbeResult) -> String {
    let mark = if result.status == ProbeStatus::Ok { "ok " } else { "-- " };
    let numbers = match result.job.kind {
        _ if result.status != ProbeStatus::Ok => format!("{:?}: {}", result.status, result.reason).to_lowercase(),
        straw_diag::ProbeKind::Pipeline => format!("{:.2}x real time on {:.2} cores", result.realtime, result.cores),
        straw_diag::ProbeKind::Fixture => "written".to_owned(),
        _ => format!("{:.0} fps on {:.2} cores", result.fps, result.cores),
    };
    format!("{mark}{}: {numbers}", result.job.label())
}

fn show(bar: &ProgressBar, progress: &Progress) {
    bar.set_length(progress.total as u64);
    bar.set_position(progress.done as u64);
    match progress.event {
        Event::Started(job) => bar.set_message(format!("{}: {}", progress.stage.label(), job.label())),
        Event::Finished(result) => bar.println(said(result)),
        Event::Done => bar.finish_with_message("done"),
    }
}

fn print(line: &Line) -> Result<()> {
    let mut out = std::io::stdout().lock();
    serde_json::to_writer(&mut out, line)?;
    out.write_all(b"\n")?;
    out.flush()?;
    Ok(())
}

fn save(path: &Path, survey: &Survey) -> Result<()> {
    let folder = path.parent().filter(|p| !p.as_os_str().is_empty()).unwrap_or(Path::new("."));
    std::fs::create_dir_all(folder)?;
    let mut file = tempfile::NamedTempFile::new_in(folder)?;
    serde_json::to_writer_pretty(&mut file, survey)?;
    file.persist(path).context("replace the survey file")?;
    Ok(())
}

fn run_survey(
    bar: &ProgressBar,
    out: Option<&Path>,
    bitrates: Option<&str>,
    timeout: Duration,
    until_stdin_closes: bool,
) -> Result<()> {
    let stopped = Arc::new(AtomicBool::new(false));
    if until_stdin_closes {
        let stopped = Arc::clone(&stopped);
        when_stdin_closes(move || stopped.store(true, Ordering::Relaxed));
    }
    let table: Vec<BitrateRow> = match bitrates {
        Some(text) => serde_json::from_str(text).context("read --bitrates")?,
        None => Vec::new(),
    };
    let bitrate = move |width: i32, height: i32, fps: i32| {
        table
            .iter()
            .find(|r| (r.width, r.height, r.fps) == (width, height, fps))
            .map_or_else(|| default_bitrate(height), |r| r.bitrate)
    };
    let worker = Worker::this_binary()?;
    let scratch = tempfile::Builder::new().prefix("straw-probe-").tempdir()?;
    let mut runner = |job: &ProbeJob| {
        if stopped.load(Ordering::Relaxed) {
            return ProbeResult::new(job.clone(), ProbeStatus::Unavailable);
        }
        run_job(&worker, job, timeout)
    };
    let mut failed_print = None;
    let mut progress = |progress: &Progress| {
        if stopped.load(Ordering::Relaxed) {
            return;
        }
        show(bar, progress);
        let (stage, done, total) = (progress.stage, progress.done, progress.total);
        let line = match progress.event {
            Event::Started(job) => Line::Started { stage, done, total, job },
            Event::Finished(result) => Line::Progress { stage, done, total, result },
            Event::Done => return,
        };
        if let Err(error) = print(&line) {
            failed_print.get_or_insert(error);
        }
    };
    let mut made = survey(&work::host(), scratch.path(), &mut runner, &mut progress, Some(&bitrate));
    if let Some(error) = failed_print {
        return Err(error.context("write progress"));
    }
    anyhow::ensure!(!stopped.load(Ordering::Relaxed), "the survey was stopped");
    made.made_at = SystemTime::now().duration_since(UNIX_EPOCH).map_or(0.0, |d| d.as_secs_f64());
    if let Some(path) = out {
        save(path, &made)?;
    }
    print(&Line::Survey { survey: &made })
}

fn main() -> Result<()> {
    let cli = Cli::parse();
    let bar = match cli.command {
        Command::Diag(Diag::Survey { .. }) => progress_bar(),
        Command::Diag(_) | Command::Serve(_) | Command::AddClient(_) => ProgressBar::hidden(),
    };
    let wanted = std::env::var("RUST_LOG").unwrap_or_else(|_| "info".into());
    tracing_subscriber::fmt()
        .with_writer(AroundBar(bar.clone()))
        .with_env_filter(tracing_subscriber::EnvFilter::new(format!("{wanted},{HEADER_LOGGERS}")))
        .init();
    match cli.command {
        Command::Serve(asked) => serve(asked),
        Command::AddClient(asked) => add_client(asked),
        Command::Diag(Diag::Survey { out, bitrates, timeout, until_stdin_closes }) => {
            run_survey(&bar, out.as_deref(), bitrates.as_deref(), Duration::from_secs(timeout), until_stdin_closes)
        }
        Command::Diag(Diag::Probe { job }) => {
            straw_av::quiet_logs();
            let job: ProbeJob = serde_json::from_str(&job).context("read the job")?;
            let result = work::run(&job);
            println!("{}", serde_json::to_string(&result)?);
            Ok(())
        }
        Command::Diag(Diag::Load { rate_mib_s, working_set_kib, seconds, threads }) => {
            let load = straw_diag::load::Load { rate_mib_s, working_set_kib, seconds, threads };
            println!("{}", serde_json::to_string(&straw_diag::load::run(&load))?);
            Ok(())
        }
        Command::Diag(Diag::Bench {
            clip,
            sink,
            threads,
            thread_type,
            encoder,
            pictures,
            distinct,
            paced,
            depth,
            decoder_options,
            heap,
            pool_cap,
            out,
        }) => {
            straw_av::quiet_logs();
            let (kind, name) = match thread_type {
                BenchThreads::Any => (ThreadType::Any, "any"),
                BenchThreads::Frame => (ThreadType::Frame, "frame"),
                BenchThreads::Slice => (ThreadType::Slice, "slice"),
            };
            let bench = Bench {
                clip,
                sink: sink.into(),
                threads: Threads { count: threads, kind },
                thread_count: threads,
                thread_kind: name.to_owned(),
                encoder,
                pictures,
                distinct,
                paced,
                depth,
                decoder_options,
                heap,
                pool_cap,
                out,
            };
            println!("{}", serde_json::to_string(&straw_diag::bench::run(&bench)?)?);
            Ok(())
        }
    }
}

impl From<BenchSink> for Sink {
    fn from(sink: BenchSink) -> Self {
        match sink {
            BenchSink::Release => Self::Release,
            BenchSink::Handoff => Self::Handoff,
            BenchSink::Copy => Self::Copy,
            BenchSink::Encode => Self::Encode,
            BenchSink::EncodeFused => Self::EncodeFused,
            BenchSink::Pictures => Self::Pictures,
            BenchSink::DmaCopy => Self::DmaCopy,
            BenchSink::DmaDecode => Self::DmaDecode,
            BenchSink::DmaCopyEncode => Self::DmaCopyEncode,
            BenchSink::DmaEncode => Self::DmaEncode,
            BenchSink::DmaPictures => Self::DmaPictures,
        }
    }
}
