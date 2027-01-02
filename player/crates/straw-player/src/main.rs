//! Straw Player: the media node Straw Link drives.
//!
//! For now it is the device survey: `straw-player diag survey` measures this
//! machine and writes the same `device.json` the Python client writes.

use std::io::Write;
use std::path::{Path, PathBuf};
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use anyhow::{Context, Result};
use clap::{Parser, Subcommand};
use serde::{Deserialize, Serialize};
use straw_diag::constants::{JOB_TIMEOUT, default_bitrate};
use straw_diag::supervise::{Worker, run_job};
use straw_diag::survey::survey;
use straw_diag::{ProbeJob, ProbeResult, Survey, work};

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

/// A line of the survey's output.
#[derive(Serialize)]
#[serde(rename_all = "lowercase")]
enum Line<'a> {
    Progress(&'a ProbeResult),
    Survey(&'a Survey),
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

fn run_survey(out: Option<&Path>, bitrates: Option<&str>, timeout: Duration) -> Result<()> {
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
    let mut progress = |result: &ProbeResult| {
        if let Err(error) = print(&Line::Progress(result)) {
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
    print(&Line::Survey(&made))
}

fn main() -> Result<()> {
    tracing_subscriber::fmt()
        .with_writer(std::io::stderr)
        .with_env_filter(tracing_subscriber::EnvFilter::try_from_default_env().unwrap_or_else(|_| "info".into()))
        .init();
    match Cli::parse().command {
        Command::Diag(Diag::Survey { out, bitrates, timeout }) => {
            run_survey(out.as_deref(), bitrates.as_deref(), Duration::from_secs(timeout))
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
