"""Device surveys for tests: made up, never measured on this machine."""

import os
import platform
import threading
from collections.abc import Callable

import av

from strawberry_remote.core.media.probe import (
    PlanPoint,
    ProbeJob,
    ProbeResult,
    Qualified,
    Recommendation,
    Survey,
)
from strawberry_remote.core.media.probe.constants import SURVEY_VERSION
from strawberry_remote.ext.api import SourceExtension, SourcePreference

CLIP = "/tmp/strawberry-probe-3f9a/clip-1280x720-30.mp4"
"""Where a probe's synthetic clip was: private, never shown."""

V4L2 = "h264_v4l2m2m"

JOBS = (
    ProbeJob(kind="fixture", width=1280, height=720, fps=30, clip=CLIP),
    ProbeJob(kind="encode", width=1280, height=720, fps=60, encoder="libx264"),
    ProbeJob(
        kind="pipeline",
        width=1280,
        height=720,
        fps=60,
        encoder="libx264",
        decoder=V4L2,
        clip=CLIP,
    ),
)


def measured(job: ProbeJob) -> ProbeResult:
    """What a probe that went well reports."""
    return ProbeResult(
        job=job, status="ok", fps=90.0, cores=1.5, realtime=1.6, frames=180
    )


def qualified(width: int, height: int, fps: int) -> Qualified:
    return Qualified(
        point=PlanPoint(width=width, height=height, fps=fps),
        encoder="libx264",
        decoder="software",
        realtime=1.5,
        cores=2.0,
    )


P720_60 = qualified(1280, 720, 60)
P1080_30 = qualified(1920, 1080, 30)
P720_30 = qualified(1280, 720, 30)


def advice(
    *points: Qualified,
    decoders: tuple[tuple[str, str], ...] = (),
    codecs: tuple[str, ...] = (),
) -> Recommendation:
    return Recommendation(
        encoder="libx264",
        decoders=decoders,
        scale="bilinear",
        qualified=points,
        prefer_codecs=codecs,
        rationale=("software keeps up",),
    )


def survey_of(
    recommendation: Recommendation,
    results: tuple[ProbeResult, ...] = (),
    **made: str | int,
) -> Survey:
    """A survey as if made on this machine, unless `made` says otherwise."""
    libavcodec = av.library_versions.get("libavcodec", (0, 0, 0))
    fields: dict[str, object] = {
        "version": SURVEY_VERSION,
        "machine": platform.machine(),
        "cpus": os.cpu_count() or 1,
        "pyav": av.__version__,
        "libavcodec": ".".join(str(part) for part in libavcodec),
        "results": results,
        "recommendation": recommendation,
        **made,
    }
    return Survey.model_validate(fields)


class Scripted:
    """A surveyor: runs `JOBS` through the runner it is handed, waiting at `gate`
    after each, then returns `made` (or raises `failure`)."""

    def __init__(self, made: Survey, failure: Exception | None = None) -> None:
        self.made: Survey = made
        self.failure: Exception | None = failure
        self.gate: threading.Event = threading.Event()
        self.calls: int = 0

    def __call__(
        self,
        progress: Callable[[ProbeResult], None],
        runner: Callable[[ProbeJob], ProbeResult],
    ) -> Survey:
        self.calls += 1
        for job in JOBS:
            progress(runner(job))
            if not self.gate.wait(10):
                raise TimeoutError("the test never opened the gate")
        if self.failure is not None:
            raise self.failure
        return self.made


class Told(SourceExtension):
    """A source that remembers every preference it is given."""

    def __init__(self) -> None:
        self.told: list[SourcePreference] = []

    def prefer(self, preference: SourcePreference) -> None:
        self.told.append(preference)
