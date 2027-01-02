//! Straw Player: the media node Straw Link drives.
//!
//! For now it is the device survey: `straw-player diag survey` measures this
//! machine and writes the same `device.json` the Python client writes.

use std::io::Write;
use std::path::{Path, PathBuf};
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use anyhow::{Context, Result};
use clap::{Parser, Subcommand};
use indicatif::{ProgressBar, ProgressDrawTarget, ProgressStyle};
use serde::{Deserialize, Serialize};
use straw_diag::constants::{JOB_TIMEOUT, default_bitrate};
use straw_diag::supervise::{Worker, run_job};
use straw_diag::survey::survey;
use straw_diag::{Event, ProbeJob, ProbeResult, ProbeStatus, Progress, Stage, Survey, work};
use tracing_subscriber::fmt::MakeWriter;

#[derive(Parser)]
#[command(name = "straw-player", version, about = "Straw Player: the media node Straw Link drives")]
struct Cli {
    #[command(subcommand)]
    command: Command,
}

#[derive(Subcommand)]
enum Command {
    /// Measure this device.
    #[command(subcommand)]
    Diag(Diag),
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
    },
    /// Run one probe (the survey runs each in a child like this); prints its result.
    Probe {
        /// The job, as JSON.
        job: String,
    },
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

fn run_survey(bar: &ProgressBar, out: Option<&Path>, bitrates: Option<&str>, timeout: Duration) -> Result<()> {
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
    let mut runner = |job: &ProbeJob| run_job(&worker, job, timeout);
    let mut failed_print = None;
    let mut progress = |progress: &Progress| {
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
        Command::Diag(Diag::Probe { .. }) => ProgressBar::hidden(),
    };
    tracing_subscriber::fmt()
        .with_writer(AroundBar(bar.clone()))
        .with_env_filter(tracing_subscriber::EnvFilter::try_from_default_env().unwrap_or_else(|_| "info".into()))
        .init();
    match cli.command {
        Command::Diag(Diag::Survey { out, bitrates, timeout }) => {
            run_survey(&bar, out.as_deref(), bitrates.as_deref(), Duration::from_secs(timeout))
        }
        Command::Diag(Diag::Probe { job }) => {
            straw_av::quiet_logs();
            let job: ProbeJob = serde_json::from_str(&job).context("read the job")?;
            let result = work::run(&job);
            println!("{}", serde_json::to_string(&result)?);
            Ok(())
        }
    }
}
