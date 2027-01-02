"""Probing everything a device offers, and recommending what to stream with."""

import os
import platform
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from typing import final

import av

from strawberry_remote.common.logs import get_logger
from strawberry_remote.core.media.accel import (
    HARDWARE_DECODERS,
    HARDWARE_ENCODERS,
    SOFTWARE,
    SYSTEM_ENCODERS,
    SYSTEM_PREFIX,
    ScaleMode,
    system_encoders,
    system_name,
)
from strawberry_remote.core.media.probe.constants import (
    DECODER_SAVING_CORES,
    DECODER_SAVING_SHARE,
    ENCODE_SIZES,
    FIXTURE_NAME,
    H264_SOURCE_CODECS,
    HEADROOM,
    PAIRS_PER_POINT,
    PLAN_POINTS,
    PROBE_FPS,
    SCALER_POINT,
    SLOW_SOFTWARE_REALTIME,
    SURVEY_VERSION,
    TRANSITION_POINTS,
)
from strawberry_remote.core.media.probe.models import (
    PlanPoint,
    ProbeJob,
    ProbeResult,
    Qualified,
    Recommendation,
    Survey,
)
from strawberry_remote.core.media.probe.supervise import run_job

logger = get_logger("diagnostics")

type Runner = Callable[[ProbeJob], ProbeResult]
type Progress = Callable[[ProbeResult], None]
type Bitrate = Callable[[int, int, int], int]


def candidates() -> tuple[list[str], list[str]]:
    """Encoders and decoders this FFmpeg build has, software first."""
    have = av.codecs_available
    outside = system_encoders()
    encoders = [
        SOFTWARE,
        *(n for n in HARDWARE_ENCODERS if n in have),
        *(SYSTEM_PREFIX + n for n in SYSTEM_ENCODERS if n in outside),
    ]
    decoders = [SOFTWARE, *(n for n in HARDWARE_DECODERS if n in have)]
    return encoders, decoders


@final
class _Run:
    """One survey's probes, in order, with what came of each."""

    def __init__(
        self, runner: Runner, progress: Progress | None, bitrate: Bitrate | None
    ) -> None:
        self.runner: Runner = runner
        self.progress: Progress | None = progress
        self.bitrate: Bitrate | None = bitrate
        self.results: list[ProbeResult] = []

    def __call__(self, job: ProbeJob) -> ProbeResult:
        if self.bitrate is not None and job.kind in ("encode", "pipeline"):
            rate = self.bitrate(job.width, job.height, job.fps)
            job = job.model_copy(update={"bitrate": rate})
        result = self.runner(job)
        # The scratch clip's path names the temp folder (and maybe the user).
        kept = result.model_copy(
            update={"job": result.job.model_copy(update={"clip": ""})}
        )
        self.results.append(kept)
        if self.progress is not None:
            self.progress(kept)
        return result


def _encoders(run: _Run, encoders: list[str]) -> dict[str, dict[int, float]]:
    """Encode speed by encoder and height, for those that work at all."""
    speeds: dict[str, dict[int, float]] = {}
    for name in encoders:
        if system_name(name) in speeds:
            continue  # PyAV's own works: no need for the system's.
        for width, height in ENCODE_SIZES:
            result = run(
                ProbeJob(
                    kind="encode",
                    width=width,
                    height=height,
                    fps=PROBE_FPS,
                    encoder=name,
                )
            )
            if result.ok:
                speeds.setdefault(name, {})[height] = result.fps
            elif result.reason != "refused":
                break
    return speeds


def _decoders(run: _Run, decoders: list[str], clips: dict[PlanPoint, str]) -> list[str]:
    """The decoders that decode the largest clip correctly."""
    largest = max(clips, key=lambda p: (p.height, p.fps), default=None)
    if largest is None:
        return [SOFTWARE]
    working: list[str] = []
    for name in decoders:
        job = ProbeJob(
            kind="decode",
            width=largest.width,
            height=largest.height,
            fps=largest.fps,
            decoder=name,
            clip=clips[largest],
        )
        if run(job).ok:
            working.append(name)
    return working or [SOFTWARE]


def _pairs(
    point: PlanPoint, speeds: dict[str, dict[int, float]], decoders: list[str]
) -> list[tuple[str, str]]:
    """Pairs worth timing at `point`: fast encoders first, hardware decoders first."""
    able = [n for n, by in speeds.items() if point.height <= max(by) or n == SOFTWARE]
    able.sort(key=lambda n: -speeds[n].get(point.height, max(speeds[n].values())))
    ordered = sorted(decoders, key=lambda n: n == SOFTWARE)
    pairs = [(encoder, decoder) for encoder in able for decoder in ordered]
    return pairs[:PAIRS_PER_POINT]


def _qualify(
    run: _Run,
    point: PlanPoint,
    clip: str,
    pairs: list[tuple[str, str]],
    scale: ScaleMode,
    source: PlanPoint | None = None,
) -> list[Qualified]:
    """Every pair that makes `point` (from `clip`, of `source` when that is not
    `point`) with headroom, cheapest first."""
    found: list[Qualified] = []
    for encoder, decoder in pairs:
        result = run(
            ProbeJob(
                kind="pipeline",
                width=point.width,
                height=point.height,
                fps=point.fps,
                encoder=encoder,
                decoder=decoder,
                scale=scale,
                clip=clip,
            )
        )
        if not result.ok or result.realtime < HEADROOM:
            continue
        found.append(
            Qualified(
                point=point,
                encoder=encoder,
                decoder=decoder,
                realtime=result.realtime,
                cores=result.cores,
                source=source,
            )
        )
    return sorted(found, key=lambda q: q.cores)


def _area_rate(point: PlanPoint) -> int:
    return point.width * point.height * point.fps


def _transitions(
    run: _Run,
    clips: dict[PlanPoint, str],
    found: dict[PlanPoint, list[Qualified]],
    speeds: dict[str, dict[int, float]],
    decoders: list[str],
    scale: ScaleMode,
) -> list[Qualified]:
    """What the largest clip becomes when it cannot be sent whole: decoding it
    costs more than a clip of the size sent (and a Pi scales in software)."""
    top = max(clips, key=_area_rate, default=None)
    if top is None or top in found:
        return []
    made: list[Qualified] = []
    smaller = sorted(
        (p for p in clips if p != top and _area_rate(p) < _area_rate(top)),
        key=lambda p: (p not in found, -_area_rate(p)),
    )
    for point in smaller[:TRANSITION_POINTS]:
        if made and point not in found:
            break  # something made it already; the rest are only fallbacks
        pairs = _pairs(point, speeds, decoders)
        cheapest = _qualify(run, point, clips[top], pairs, scale, source=top)
        made.extend(cheapest[:1])
    return made


def _scale(run: _Run, clips: dict[PlanPoint, str]) -> ScaleMode:
    """The cheap scaler when software alone is short of CPU at 720p30."""
    point = SCALER_POINT
    clip = clips.get(point)
    if clip is None:
        return "bicubic"
    job = ProbeJob(
        kind="pipeline",
        width=point.width,
        height=point.height,
        fps=point.fps,
        clip=clip,
    )
    result = run(job)
    slow = not result.ok or result.realtime < SLOW_SOFTWARE_REALTIME
    return "fast_bilinear" if slow else "bicubic"


def _cheapest(found: list[Qualified], hardware: bool) -> Qualified | None:
    picked = [q for q in found if (q.decoder != SOFTWARE) == hardware]
    return min(picked, key=lambda q: q.cores, default=None)


def _decoder(found: dict[PlanPoint, list[Qualified]], cpus: int) -> str:
    """The hardware decoder, where it qualifies and saves real CPU; else software."""
    enough = max(DECODER_SAVING_CORES, DECODER_SAVING_SHARE * cpus)
    for pairs in found.values():
        hard, soft = _cheapest(pairs, True), _cheapest(pairs, False)
        if hard is None:
            continue
        if soft is None or soft.cores - hard.cores >= enough:
            return hard.decoder
    return SOFTWARE


def _recommend(
    found: dict[PlanPoint, list[Qualified]], scale: ScaleMode, cpus: int
) -> Recommendation:
    """One encoder and decoder for every point, the cheapest that qualify."""
    if not found:
        return Recommendation(
            scale=scale,
            rationale=("nothing kept up with headroom; staying on software at 480p30",),
        )
    decoder = _decoder(found, cpus)
    chosen: list[Qualified] = []
    for pairs in found.values():
        same = [q for q in pairs if q.decoder == decoder] or pairs
        chosen.append(min(same, key=lambda q: q.cores))
    top = max(chosen, key=lambda q: q.point.height * q.point.width * q.point.fps)
    hardware = decoder != SOFTWARE
    rationale = [
        f"{q.point.label}: {q.decoder} -> {q.encoder}, {q.realtime:.2f}x real time "
        + f"on {q.cores:.2f} cores"
        for q in chosen
    ]
    return Recommendation(
        encoder=top.encoder,
        decoders=(("h264", decoder),) if hardware else (),
        scale=scale,
        qualified=tuple(chosen),
        prefer_codecs=H264_SOURCE_CODECS if hardware else (),
        rationale=tuple(rationale),
    )


def _clips(run: _Run, scratch: str) -> dict[PlanPoint, str]:
    """Write one synthetic clip per plan point; those that could be made."""
    clips: dict[PlanPoint, str] = {}
    for width, height, fps in PLAN_POINTS:
        path = str(Path(scratch) / FIXTURE_NAME.format(w=width, h=height, fps=fps))
        job = ProbeJob(kind="fixture", width=width, height=height, fps=fps, clip=path)
        if run(job).ok:
            clips[PlanPoint(width=width, height=height, fps=fps)] = path
    return clips


def _with_transitions(
    advice: Recommendation, transitions: list[Qualified]
) -> Recommendation:
    said = [
        f"from {q.source.label if q.source else '?'}: {q.point.label} on {q.decoder} "
        + f"-> {q.encoder}, {q.realtime:.2f}x real time on {q.cores:.2f} cores"
        for q in transitions
    ]
    return advice.model_copy(
        update={
            "transitions": tuple(transitions),
            "rationale": (*advice.rationale, *said),
        }
    )


def survey(
    progress: Progress | None = None,
    runner: Runner = run_job,
    bitrate: Bitrate | None = None,
) -> Survey:
    """Probe this device and recommend how it should stream, at the bitrates
    `bitrate(width, height, fps)` the stream would use."""
    run = _Run(runner, progress, bitrate)
    encoders, decoders = candidates()
    logger.info("surveying encoders {} and decoders {}", encoders, decoders)
    found: dict[PlanPoint, list[Qualified]] = {}
    with tempfile.TemporaryDirectory(prefix="strawberry-probe-") as scratch:
        clips = _clips(run, scratch)
        speeds = _encoders(run, encoders)
        working = _decoders(run, decoders, clips)
        scale = _scale(run, clips)
        for fps in sorted({p.fps for p in clips}, reverse=True):
            same_rate = sorted(
                (p for p in clips if p.fps == fps), key=lambda p: -p.height
            )
            for point in same_rate:
                pairs = _pairs(point, speeds, working)
                made = _qualify(run, point, clips[point], pairs, scale)
                if made:
                    found[point] = made
                    break
        transitions = _transitions(run, clips, found, speeds, working, scale)
    version = av.library_versions.get("libavcodec", (0, 0, 0))
    cpus = os.cpu_count() or 1
    return Survey(
        version=SURVEY_VERSION,
        machine=platform.machine(),
        cpus=cpus,
        pyav=av.__version__,
        libavcodec=".".join(str(part) for part in version),
        results=tuple(run.results),
        recommendation=_with_transitions(_recommend(found, scale, cpus), transitions),
        made_at=time.time(),
    )
