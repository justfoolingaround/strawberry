"""Opening the decoder for a stream: threaded software, or a hardware block."""

from __future__ import annotations

import time
from typing import final

from av import Packet, VideoCodecContext, VideoFrame
from av.codec.context import ThreadType
from av.stream import Stream
from av.video.stream import VideoStream

from strawberry.common.logs import get_logger
from strawberry.core.media.accel.constants import (
    CUVID_H264,
    SOFTWARE,
    V4L2_DECODE_BUFFERS,
    V4L2_H264,
    V4L2_IN_FLIGHT,
    V4L2_MAX_NAP_SECONDS,
    V4L2_PTS_SLACK,
    V4L2_RATE_FLOOR,
    V4L2_STALL_PACKETS,
    V4L2_STALL_SECONDS,
)
from strawberry.core.media.source.types import Decoder
from strawberry.core.media.typed_av import as_video_decoder, video_context

logger = get_logger("sources")

HARDWARE_DECODERS = (V4L2_H264, CUVID_H264)
"""The in-process hardware decoders this module knows how to set up."""


@final
class DecoderStalled(RuntimeError):
    """A hardware decoder took packets and stopped giving pictures back."""


@final
class PacedDecoder:
    """A V4L2 decoder fed no faster than it decodes: upstream's loses every later
    picture once ~16 packets wait in it. Unshowable ones retire as others come."""

    def __init__(self, context: VideoCodecContext) -> None:
        self._decoder: Decoder[VideoFrame] = as_video_decoder(context)
        self._waiting: list[int] = []
        self._made: int = 0
        self._started: float | None = None
        self._last: float | None = None
        self._offset: int | None = None
        self._discard: set[int] = set()

    def _restamp(self, frames: list[VideoFrame]) -> None:
        """Give each picture the time of the packet it came from. The V4L2 block
        hands times back shifted (a stream starting below zero wraps by 2^32 us,
        4294 s): the shift is learned against the packets given, and learned again
        if a picture stops matching one."""
        for frame in frames:
            if frame.pts is None or not self._waiting:
                continue
            raw = frame.pts
            shown = self._match(raw - (self._offset or 0))
            if shown is None:
                offset = raw - min(self._waiting)
                if offset != self._offset:
                    logger.info(
                        "the V4L2 decoder's times are {} ticks off; corrected", offset
                    )
                self._offset = offset
                shown = self._match(raw - offset)
            if shown is not None:
                frame.pts = shown

    def _match(self, pts: int) -> int | None:
        """The given packet time `pts` is, allowing the block's rounding to us."""
        near = min(self._waiting, key=lambda given: abs(given - pts))
        return near if abs(near - pts) <= V4L2_PTS_SLACK else None

    def _nap(self) -> None:
        over = len(self._waiting) - V4L2_IN_FLIGHT
        if over <= 0 or self._started is None:
            return
        elapsed = time.monotonic() - self._started
        rate = max(self._made / elapsed if elapsed > 0 else 0.0, V4L2_RATE_FLOOR)
        time.sleep(min(over / rate, V4L2_MAX_NAP_SECONDS))

    def _check(self) -> None:
        """Raise when far behind and silent: the decoder has wedged for good."""
        if len(self._waiting) < V4L2_STALL_PACKETS:
            return
        since = time.monotonic() - (self._last or self._started or time.monotonic())
        if since >= V4L2_STALL_SECONDS:
            raise DecoderStalled(
                f"{len(self._waiting)} packets in and no picture for {since:.1f}s"
            )

    def decode[S: Stream](self, packet: Packet[S] | None = None, /) -> list[VideoFrame]:
        if self._started is None:
            self._started = time.monotonic()
        if packet is not None:
            self._check()
            self._nap()
            if packet.pts is not None:
                self._waiting.append(packet.pts)
                if packet.is_discard:
                    self._discard.add(packet.pts)
        frames = self._decoder.decode(packet)
        self._restamp(frames)
        shown = [f.pts for f in frames if f.pts is not None]
        if shown:
            newest = max(shown)
            self._waiting = [pts for pts in self._waiting if pts > newest]
        elif packet is not None and packet.pts is None:
            self._waiting.append(0)
        self._made += len(frames)
        if frames:
            self._last = time.monotonic()
        return self._shown(frames)

    def _shown(self, frames: list[VideoFrame]) -> list[VideoFrame]:
        """All but the pictures of packets the container says to discard (the run-up
        to an MP4's start): the software decoder drops them, the V4L2 block not."""
        if not self._discard:
            return frames
        kept: list[VideoFrame] = []
        for frame in frames:
            if frame.pts is not None and frame.pts in self._discard:
                self._discard.discard(frame.pts)
                continue
            kept.append(frame)
        return kept


def threaded(stream: VideoStream) -> VideoCodecContext:
    """The stream's own decoder, on every core: 1.7x on a Pi 4, 3x on a laptop."""
    context = stream.codec_context
    if context.is_open:
        return context
    context.thread_type = ThreadType.AUTO
    context.thread_count = 0
    return context


def open_video_decoder(stream: VideoStream, name: str) -> Decoder[VideoFrame]:
    """A decoder for `stream`: `name`'s hardware, or threaded software."""
    if name == SOFTWARE:
        return as_video_decoder(threaded(stream))
    decoder = video_context(name, "r")
    # Only what the bitstream cannot say: a preset size hangs the V4L2 decoder.
    decoder.extradata = stream.codec_context.extradata
    decoder.pkt_timebase = stream.time_base
    logger.info("decoding {} on {}", stream.codec_context.name, name)
    if name == V4L2_H264:
        decoder.options = {"num_capture_buffers": str(V4L2_DECODE_BUFFERS)}
        return PacedDecoder(decoder)
    return as_video_decoder(decoder)
