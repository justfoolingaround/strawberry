"""Synthetic pictures and clips: moving detail, no network, nothing private."""

from __future__ import annotations

from collections.abc import Iterator
from fractions import Fraction
from pathlib import Path
from typing import Protocol, cast

import av
import av.filter
from av import Packet, VideoCodecContext, VideoFrame
from av.error import EOFError as FFmpegEOF
from av.stream import Stream
from av.video.frame import PictureType

from strawberry_remote.common.logs import get_logger
from strawberry_remote.core.media.probe.constants import (
    FIXTURE_B_FRAMES,
    FIXTURE_BITS_PER_PIXEL,
    FIXTURE_NOISE,
    FIXTURE_PRESET,
    PROBE_SECONDS,
)
from strawberry_remote.core.media.typed_av import as_video_encoder

logger = get_logger("diagnostics")


class _Added(Protocol):
    @property
    def codec_context(self) -> VideoCodecContext: ...


class _Box(Protocol):
    def add_stream(self, codec_name: str, /, rate: Fraction) -> _Added: ...
    def mux(self, packets: list[Packet[Stream]], /) -> None: ...


def pictures(width: int, height: int, fps: int, seconds: float) -> Iterator[VideoFrame]:
    """ffmpeg's testsrc2: colour bars, a moving gradient, a counter."""
    graph = av.filter.Graph()
    source = graph.add(
        "testsrc2", f"size={width}x{height}:rate={fps}:duration={seconds}"
    )
    # Grain, so the clip costs what filmed video costs to code, not a flat chart.
    grain = graph.add("noise", FIXTURE_NOISE)
    sink = graph.add("buffersink")
    source.link_to(grain)
    grain.link_to(sink)
    graph.configure()
    while True:
        try:
            frame = graph.pull()
        except (FFmpegEOF, BlockingIOError) as end:
            logger.debug("the test pattern ended: {}", end)
            return
        if isinstance(frame, VideoFrame):
            # testsrc2 marks every picture as a key frame; encoders would obey.
            frame.pict_type = PictureType.NONE
            yield frame


def fixture_bitrate(width: int, height: int, fps: int) -> int:
    """What a streaming site spends on this size and rate (1080p60: ~9 Mb/s)."""
    return int(width * height * fps * FIXTURE_BITS_PER_PIXEL)


def make_clip(path: Path, width: int, height: int, fps: int) -> Path:
    """An H.264 file like a real source: High profile, B-frames, 1 s GOP."""
    with av.open(str(path), "w") as box:
        muxer = cast("_Box", cast("object", box))
        context = muxer.add_stream("libx264", rate=Fraction(fps)).codec_context
        context.width = width
        context.height = height
        context.pix_fmt = "yuv420p"
        context.gop_size = fps
        context.bit_rate = fixture_bitrate(width, height, fps)
        context.options = {"preset": FIXTURE_PRESET, "bf": FIXTURE_B_FRAMES}
        encoder = as_video_encoder(context)
        for frame in pictures(width, height, fps, PROBE_SECONDS):
            muxer.mux(encoder.encode(frame))
        muxer.mux(encoder.encode(None))
    return path
