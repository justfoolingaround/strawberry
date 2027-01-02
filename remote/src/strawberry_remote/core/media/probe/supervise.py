"""Running one probe in a child process, with a deadline it cannot ignore."""

import os
import signal
import subprocess
import sys

from pydantic import ValidationError

from strawberry_remote.common.logs import get_logger
from strawberry_remote.core.media.probe.classify import classify
from strawberry_remote.core.media.probe.constants import (
    JOB_TIMEOUT_SECONDS,
    KILL_WAIT_SECONDS,
    WORKER_MODULE,
)
from strawberry_remote.core.media.probe.models import ProbeJob, ProbeResult

logger = get_logger("diagnostics")


def _kill(child: subprocess.Popen[str]) -> None:
    """Kill the probe and everything it started (an ffmpeg), then reap it."""
    if sys.platform != "win32":
        try:
            os.killpg(child.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError) as exc:
            logger.debug("probe group {} was already gone: {}", child.pid, exc)
    child.kill()
    try:
        _ = child.wait(KILL_WAIT_SECONDS)
    except subprocess.TimeoutExpired:
        logger.warning("probe process {} did not exit after being killed", child.pid)


def _failed(
    job: ProbeJob, reason: str, explanation: str, remedy: str = ""
) -> ProbeResult:
    return ProbeResult(
        job=job,
        status="failed",
        reason=reason,
        explanation=explanation,
        remedy=remedy,
    )


def run_job(job: ProbeJob, timeout: float = JOB_TIMEOUT_SECONDS) -> ProbeResult:
    """Run `job` in a fresh interpreter; a hang or crash becomes a result too."""
    child = subprocess.Popen(
        [sys.executable, "-m", WORKER_MODULE, job.model_dump_json()],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        stdin=subprocess.DEVNULL,
        text=True,
        start_new_session=True,
    )
    try:
        out, err = child.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        _kill(child)
        logger.warning("{}: no answer in {:.0f}s, killed", job.label, timeout)
        return ProbeResult(
            job=job,
            status="timeout",
            reason="timeout",
            explanation=f"no answer in {timeout:.0f}s: the driver or device hung",
            remedy="leave it off; it hangs rather than failing",
        )
    line = next(
        (line for line in reversed(out.splitlines()) if line.startswith("{")), None
    )
    if line is not None:
        try:
            result = ProbeResult.model_validate_json(line)
        except ValidationError as exc:
            logger.warning("{}: the probe answered nonsense: {}", job.label, exc)
            return _failed(job, "malformed", "the probe's answer could not be read")
        if result.job != job:
            return _failed(job, "malformed", "the probe answered for another job")
        if child.returncode != 0:
            logger.warning(
                "{}: answered, then exited with {}", job.label, child.returncode
            )
            why = f"it answered, then crashed (exit {child.returncode})"
            return _failed(job, "crashed", why, classify(err).remedy)
        logger.info(
            "{}: {}{}",
            job.label,
            result.status,
            f" ({result.reason})" if result.reason else "",
        )
        return result
    reason = classify(err)
    logger.warning("{}: the probe crashed (exit {})", job.label, child.returncode)
    return ProbeResult(
        job=job,
        status="failed",
        reason="crashed",
        explanation=f"crashed (exit {child.returncode}): {reason.explanation}",
        remedy=reason.remedy,
    )
