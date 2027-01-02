"""One probe, run in a child process so a hung or crashing driver cannot
take the caller with it. Prints one JSON `ProbeResult` line."""

import itertools
import os
import sys
import time
from collections.abc import Callable
from fractions import Fraction
from pathlib import Path
from typing import NamedTuple, final

import av
import av.logging
from av.error import EOFError as FFmpegEOF
from av.error import FFmpegError
from loguru import logger

from strawberry_remote.core.media.accel import (
    SOFTWARE,
    Acceleration,
    EncoderRequest,
    ParameterSets,
    VideoEncoder,
    open_named,
    open_software,
    open_video_decoder,
)
from strawberry_remote.core.media.codecs.specs import VIDEO_CODECS
from strawberry_remote.core.media.encode.video import codec_family, packetizer_input
from strawberry_remote.core.media.probe.classify import classify
from strawberry_remote.core.media.probe.constants import (
    DISTINCT_PICTURES,
    PIPELINE_SLACK_PICTURES,
    PROBE_BITRATES,
    PROBE_SECONDS,
)
from strawberry_remote.core.media.probe.fixture import make_clip, pictures
from strawberry_remote.core.media.probe.models import ProbeJob, ProbeResult
from strawberry_remote.core.media.source.pyav_source import PyAVSource

H264 = VIDEO_CODECS["H264"]


def _bitrate(height: int) -> int:
    return PROBE_BITRATES.get(height, PROBE_BITRATES[max(PROBE_BITRATES)])


@final
class Measured[T](NamedTuple):
    """What a piece of work returned, its wall seconds, and the cores it used."""

    out: T
    wall: float
    cores: float


def _cpu() -> float:
    """CPU seconds of this process and of its finished children (a system ffmpeg)."""
    times = os.times()
    return times.user + times.system + times.children_user + times.children_system


def _timed[T](work: Callable[[], T]) -> Measured[T]:
    wall, cpu = time.perf_counter(), _cpu()
    out = work()
    wall, cpu = time.perf_counter() - wall, _cpu() - cpu
    return Measured(out, wall, cpu / wall if wall else 0.0)


def _encoder(job: ProbeJob, time_base: Fraction) -> VideoEncoder:
    request = EncoderRequest(
        H264,
        width=job.width,
        height=job.height,
        framerate=job.fps,
        time_base=time_base,
        bitrate=job.bitrate or _bitrate(job.height),
    )
    if job.encoder == SOFTWARE:
        return open_software(request).encoder
    return open_named(request, job.encoder).encoder


def encode(job: ProbeJob) -> ProbeResult:
    """Encode synthetic pictures; every one must come out, the first a key frame."""
    time_base = Fraction(1, job.fps)
    encoder = _encoder(job, time_base)
    # A few distinct pictures, reused: 3 s of raw 1080p60 would be 534 MiB.
    seconds = min(PROBE_SECONDS, DISTINCT_PICTURES / job.fps)
    distinct = [
        f.reformat(format=encoder.pix_fmt)
        for f in pictures(job.width, job.height, job.fps, seconds)
    ]
    total = job.fps * PROBE_SECONDS
    spec = H264.nal
    if spec is None:
        raise TypeError("H.264 has no NAL units in the codec table")
    sets = ParameterSets(spec)

    def run() -> tuple[int, int, bool]:
        made = keys = 0
        first_key = False
        for index in range(total + 1):
            frame = None if index == total else distinct[index % len(distinct)]
            if frame is not None:
                frame.pts, frame.time_base = index, time_base
            for made_picture in encoder.encode(frame):
                payload = packetizer_input(H264, made_picture.annex_b)
                shaped = sets.shape(payload) if isinstance(payload, list) else None
                if shaped is None:
                    continue
                types = {spec.type(nalu) for nalu in shaped}
                key = spec.parameter_set_types <= types and bool(
                    spec.keyframe_types & types
                )
                first_key = first_key or (made == 0 and key)
                made += 1
                keys += key
        return made, keys, first_key

    try:
        (made, keys, first_key), wall, cores = _timed(run)
    finally:
        encoder.close()
    status = "ok" if made == total and first_key else "invalid"
    why = "" if status == "ok" else f"{made} of {total} pictures came out"
    return ProbeResult(
        job=job,
        status=status,
        reason="" if status == "ok" else "lost_frames",
        explanation=why,
        fps=total / wall,
        cores=cores,
        frames=made,
        keyframes=keys,
    )


def decode(job: ProbeJob) -> ProbeResult:
    """Decode a synthetic clip; every picture must come out, in order, timed."""
    with av.open(job.clip) as box:
        stream = box.streams.video[0]
        total = stream.frames
        decoder = open_video_decoder(stream, job.decoder)

        def run() -> list[int | None]:
            times: list[int | None] = []
            for packet in [*box.demux(stream), None]:
                if packet is not None and packet.size == 0:
                    continue
                try:
                    times += [frame.pts for frame in decoder.decode(packet)]
                except FFmpegEOF:
                    logger.debug("the decoder ended before the clip did")
                    break
            return times

        times, wall, cores = _timed(run)
    timed = [t for t in times if t is not None]
    ordered = len(timed) == len(times) and timed == sorted(timed)
    # The VideoCore drops a picture or two before the first it can show.
    complete = len(times) >= total - PIPELINE_SLACK_PICTURES
    status = "ok" if ordered and complete else "invalid"
    why = "" if ordered else "pictures came out untimed or out of order"
    why = why or ("" if complete else f"{len(times)} of {total} pictures came out")
    return ProbeResult(
        job=job,
        status=status,
        reason="" if status == "ok" else "bad_output",
        explanation=why,
        fps=len(times) / wall,
        cores=cores,
        frames=len(times),
    )


def pipeline(job: ProbeJob) -> ProbeResult:
    """The whole source: demux, decode, fit, encode, as a stream is made."""
    accel = Acceleration(
        encoder=job.encoder,
        decoders=((codec_family("h264"), job.decoder),),
        scale=job.scale,
    )
    source = PyAVSource(
        job.clip,
        width=job.width,
        height=job.height,
        framerate=job.fps,
        bitrate=job.bitrate or _bitrate(job.height),
        buffered=True,
        accel=accel,
    )
    try:
        times, wall, cores = _timed(
            lambda: [item.pts for item in source.stream_video_timed()]
        )
        used = (source.encoder_name, source.decoder_name)
    finally:
        source.close()
    made = len(times)
    wanted_encoder = H264.encoder if job.encoder == SOFTWARE else job.encoder
    if used != (wanted_encoder, job.decoder):
        return ProbeResult(
            job=job,
            status="failed",
            reason="fell_back",
            explanation=f"ran on {used[1]} -> {used[0]} instead",
        )
    realtime = made / job.fps / wall if wall else 0.0
    wanted = job.fps * PROBE_SECONDS
    timed = [t for t in times if t is not None]
    in_order = len(timed) == made and all(b > a for a, b in itertools.pairwise(timed))
    whole = made >= wanted - PIPELINE_SLACK_PICTURES
    if not (in_order and whole):
        why = (
            "pictures came out untimed or out of order"
            if not in_order
            else (f"{made} of {wanted} pictures came out")
        )
        return ProbeResult(
            job=job,
            status="invalid",
            reason="lost_frames",
            explanation=why,
            frames=made,
            realtime=realtime,
            cores=cores,
        )
    return ProbeResult(
        job=job,
        status="ok",
        fps=made / wall if wall else 0.0,
        cores=cores,
        realtime=realtime,
        frames=made,
    )


def fixture(job: ProbeJob) -> ProbeResult:
    """Write the synthetic clip other probes decode."""
    _ = make_clip(Path(job.clip), job.width, job.height, job.fps)
    return ProbeResult(job=job, status="ok")


def run(job: ProbeJob) -> ProbeResult:
    """Run `job`, turning any failure into a result with its reason."""
    work = {
        "encode": encode,
        "decode": decode,
        "pipeline": pipeline,
        "fixture": fixture,
    }
    with av.logging.Capture() as said:
        try:
            return work[job.kind](job)
        except (FFmpegError, OSError, ValueError, RuntimeError) as exc:
            heard = " ".join(message for _, _, message in said[-8:])
            reason = classify(f"{exc} {heard}")
            status = "unavailable" if reason.code == "unavailable" else "failed"
            return ProbeResult(
                job=job,
                status=status,
                reason=reason.code,
                explanation=reason.explanation,
                remedy=reason.remedy,
            )


def main() -> None:
    logger.remove()
    av.logging.set_level(av.logging.ERROR)
    job = ProbeJob.model_validate_json(sys.argv[1])
    _ = sys.stdout.write(run(job).model_dump_json() + "\n")
    _ = sys.stdout.flush()


if __name__ == "__main__":
    main()
