//! Running one probe in a child process, with a deadline it cannot ignore.

use std::io::Read;
use std::os::unix::process::ExitStatusExt;
use std::path::PathBuf;
use std::process::{Command, ExitStatus, Stdio};
use std::thread::JoinHandle;
use std::time::{Duration, Instant};

use process_wrap::std::{CommandWrap, ProcessGroup};

use crate::classify::classify;
use crate::constants::STDERR_LINES;
use crate::models::{ProbeJob, ProbeResult, ProbeStatus};
use crate::work::RAW;

/// How often a running probe is looked at.
const POLL: Duration = Duration::from_millis(20);

/// The program a probe runs in: `program args… <job json>`.
#[derive(Clone, Debug)]
pub struct Worker {
    /// The executable.
    pub program: PathBuf,
    /// Arguments before the job.
    pub args: Vec<String>,
}

impl Worker {
    /// This very binary, as `straw-player diag probe <job>`.
    pub fn this_binary() -> std::io::Result<Self> {
        Ok(Self { program: std::env::current_exe()?, args: vec!["diag".into(), "probe".into()] })
    }
}

fn reader(mut pipe: impl Read + Send + 'static) -> JoinHandle<String> {
    std::thread::spawn(move || {
        let mut text = Vec::new();
        let _ = pipe.read_to_end(&mut text);
        String::from_utf8_lossy(&text).into_owned()
    })
}

fn exit_code(status: ExitStatus) -> i32 {
    status.code().unwrap_or_else(|| -status.signal().unwrap_or(0))
}

fn failed(job: &ProbeJob, reason: &str, explanation: String, remedy: String) -> ProbeResult {
    ProbeResult::failed(job.clone(), ProbeStatus::Failed, reason, explanation, remedy)
}

fn tail(text: &str) -> String {
    let lines: Vec<&str> = text.lines().collect();
    lines[lines.len().saturating_sub(STDERR_LINES)..].join(" ")
}

/// Run `job` in a fresh process; a hang or crash becomes a result too. A hung
/// probe is killed with everything it started (its whole process group).
#[must_use]
pub fn run_job(worker: &Worker, job: &ProbeJob, timeout: Duration) -> ProbeResult {
    let json = serde_json::to_string(job).expect("a job always serialises");
    let mut command = Command::new(&worker.program);
    command.args(&worker.args).arg(json).stdin(Stdio::null()).stdout(Stdio::piped()).stderr(Stdio::piped());
    let mut child = match CommandWrap::from(command).wrap(ProcessGroup::leader()).spawn() {
        Ok(child) => child,
        Err(error) => {
            tracing::warn!(probe = %job.label(), %error, "could not start the probe");
            return failed(job, "crashed", "the probe could not be started".into(), String::new());
        }
    };
    let out = child.stdout().take().map(reader);
    let err = child.stderr().take().map(reader);
    let started = Instant::now();
    let status = loop {
        match child.try_wait() {
            Ok(Some(status)) => break status,
            Ok(None) if started.elapsed() < timeout => std::thread::sleep(POLL),
            Ok(None) | Err(_) => {
                if let Err(error) = child.kill() {
                    tracing::warn!(probe = %job.label(), %error, "the hung probe could not be killed");
                }
                tracing::warn!(probe = %job.label(), seconds = timeout.as_secs(), "no answer, killed");
                return ProbeResult::failed(
                    job.clone(),
                    ProbeStatus::Timeout,
                    "timeout",
                    format!("no answer in {}s: the driver or device hung", timeout.as_secs()),
                    "leave it off; it hangs rather than failing".into(),
                );
            }
        }
    };
    let out = out.and_then(|h| h.join().ok()).unwrap_or_default();
    let err = err.and_then(|h| h.join().ok()).unwrap_or_default();
    judge(job, exit_code(status), &out, &err)
}

/// What a finished probe's output and exit code amount to.
fn judge(job: &ProbeJob, code: i32, out: &str, err: &str) -> ProbeResult {
    let Some(line) = out.lines().rev().find(|l| l.starts_with('{')) else {
        let reason = classify(err);
        tracing::warn!(probe = %job.label(), code, "the probe crashed");
        return failed(job, "crashed", format!("crashed (exit {code}): {}", reason.explanation), reason.remedy);
    };
    let Ok(mut result) = serde_json::from_str::<ProbeResult>(line) else {
        tracing::warn!(probe = %job.label(), "the probe answered nonsense");
        return failed(job, "malformed", "the probe's answer could not be read".into(), String::new());
    };
    if result.job != *job {
        return failed(job, "malformed", "the probe answered for another job".into(), String::new());
    }
    if code != 0 {
        tracing::warn!(probe = %job.label(), code, "answered, then exited");
        return failed(job, "crashed", format!("it answered, then crashed (exit {code})"), classify(err).remedy);
    }
    if result.reason == RAW {
        let reason = classify(&format!("{} {}", result.explanation, tail(err)));
        result.status = if reason.code == "unavailable" { ProbeStatus::Unavailable } else { ProbeStatus::Failed };
        result.reason = reason.code;
        result.explanation = reason.explanation;
        result.remedy = reason.remedy;
    }
    tracing::info!(probe = %job.label(), status = ?result.status, reason = %result.reason, "probed");
    result
}

#[cfg(test)]
mod tests {
    use std::path::Path;

    use super::*;
    use crate::models::ProbeKind;

    fn job(behaviour: &str, clip: &str) -> ProbeJob {
        let mut job = ProbeJob::new(ProbeKind::Encode, 64, 48, 30);
        job.encoder = behaviour.into();
        job.clip = clip.into();
        job
    }

    /// A stand-in worker: a shell script that reads the job JSON from `$1`.
    fn fake(script: &str) -> Worker {
        Worker { program: "sh".into(), args: vec!["-c".into(), script.into(), "sh".into()] }
    }

    const ANSWER: &str = r#"echo '{"job":'"$1"',"status":"ok","fps":99.0}'"#;

    #[test]
    fn the_worker_s_answer_is_its_last_json_line() {
        let script = format!("echo '{{\"old\":1}}'; {ANSWER}");
        let result = run_job(&fake(&script), &job("answer", ""), Duration::from_secs(10));
        assert_eq!((result.status, result.fps), (ProbeStatus::Ok, 99.0));
    }

    #[test]
    fn a_crashed_probe_is_a_failure_with_its_reason() {
        let script = "echo 'open /dev/video11: Permission denied' >&2; exit 3";
        let result = run_job(&fake(script), &job("crash", ""), Duration::from_secs(10));
        assert_eq!((result.status, result.reason.as_str()), (ProbeStatus::Failed, "crashed"));
        assert!(result.explanation.contains("exit 3"));
        assert!(result.remedy.contains("render groups"));
    }

    #[test]
    fn an_answer_that_cannot_be_trusted_is_a_failure() {
        let stranger = r#"echo '{"job":{"kind":"decode","width":1,"height":1,"fps":1},"status":"ok","fps":5.0}'"#;
        let answer_crash = format!("{ANSWER}; exit 3");
        for (script, reason) in
            [("echo '{nonsense'", "malformed"), (stranger, "malformed"), (answer_crash.as_str(), "crashed")]
        {
            let result = run_job(&fake(script), &job("x", ""), Duration::from_secs(10));
            assert_eq!((result.status, result.reason.as_str()), (ProbeStatus::Failed, reason), "{script}");
            assert!(result.fps.abs() < f64::EPSILON);
        }
    }

    #[test]
    fn a_raw_failure_is_classified_with_ffmpeg_s_own_words() {
        let script = r#"echo '[h264_nvenc] Cannot load libnvidia-encode.so.1' >&2;
            echo '{"job":'"$1"',"status":"failed","reason":"raw","explanation":"open encoder: Operation not permitted"}'"#;
        let result = run_job(&fake(script), &job("h264_nvenc", ""), Duration::from_secs(10));
        assert_eq!((result.status, result.reason.as_str()), (ProbeStatus::Failed, "runtime_missing"));
        assert_eq!(result.remedy, "install the NVIDIA driver");
    }

    fn gone(pid: i32) -> bool {
        let status = format!("/proc/{pid}/status");
        let deadline = Instant::now() + Duration::from_secs(3);
        while Instant::now() < deadline {
            let Ok(text) = std::fs::read_to_string(&status) else { return true };
            let state = text.lines().find(|l| l.starts_with("State:")).unwrap_or("");
            if state.split_whitespace().nth(1).is_some_and(|s| s.contains('Z')) {
                return true;
            }
            std::thread::sleep(Duration::from_millis(50));
        }
        false
    }

    #[test]
    fn a_hung_probe_is_killed_with_everything_it_started() {
        let dir = tempfile::tempdir().unwrap();
        let note = dir.path().join("grandchild.pid");
        let script = format!("sleep 300 & echo $! > {}; sleep 300", note.display());
        let started = Instant::now();
        let result = run_job(&fake(&script), &job("orphan", ""), Duration::from_secs(2));
        assert!(started.elapsed() < Duration::from_secs(10));
        assert_eq!((result.status, result.reason.as_str()), (ProbeStatus::Timeout, "timeout"));
        let grandchild: i32 = std::fs::read_to_string(Path::new(&note)).unwrap().trim().parse().unwrap();
        assert!(gone(grandchild), "the probe's own child outlived it");
    }
}
