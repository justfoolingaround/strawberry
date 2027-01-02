"""A source that draws its own picture, for when there is nothing to play.

A stream that stays open between items needs something to send while the next
one is being resolved or the queue is empty. This is that: a callback is asked
for a picture each frame (less often where drawing is slow) and the result is
encoded with the same encoder, and sent on the same stream, as a file would be.
It has no audio of its own; the playback sends silence for it (`SourceSwitch`).
"""

import fractions
import math
import threading
import time
from collections.abc import Callable, Iterator
from typing import final

import av
from av import VideoFrame
from av.error import FFmpegError

from strawberry_remote.common.logs import get_logger
from strawberry_remote.core.media.accel import (
    SOFTWARE_ONLY,
    Acceleration,
    EncoderFailed,
    EncoderRequest,
    ParameterSets,
    open_encoder,
    open_software,
)
from strawberry_remote.core.media.codecs.specs import VideoCodec
from strawberry_remote.core.media.encode.video import packetizer_input
from strawberry_remote.core.media.frames import Timed, VideoPayload
from strawberry_remote.core.media.source.constants import SLATE_DRAW_SHARE
from strawberry_remote.core.media.source.types import StreamPlan

logger = get_logger("slate")

Draw = Callable[[float, int, int], VideoFrame]


@final
class _Reader:
    def __init__(self, slate: "SlateSource") -> None:
        self._slate = slate
        self._closed = threading.Event()

    def close(self) -> None:
        self._closed.set()

    def iter_packets(self) -> Iterator[VideoPayload]:
        for item in self.iter_timed():
            yield item.payload

    def iter_timed(self) -> Iterator[Timed[VideoPayload]]:
        slate = self._slate
        plan, codec = slate.plan(), slate.codec
        fps = plan.fps
        request = EncoderRequest(
            codec,
            width=plan.width,
            height=plan.height,
            framerate=fps,
            time_base=fractions.Fraction(1, fps),
            bitrate=min(plan.bitrate, slate.bitrate),
            bitrate_max=min(plan.bitrate_max, slate.bitrate * 2),
            profile=slate.profile,
        )
        opened = open_encoder(request, slate.accel.encoder)
        encoder = opened.encoder
        sets = ParameterSets(codec.nal) if codec.nal is not None else None
        index = 0
        redraw_at = 0
        frame: VideoFrame | None = None
        try:
            while not self._closed.is_set():
                if (
                    frame is None
                    or index >= redraw_at
                    or frame.format.name != encoder.pix_fmt
                ):
                    started = time.perf_counter()
                    frame = self._picture(index / fps, encoder.pix_fmt)
                    took = time.perf_counter() - started
                    redraw_at = index + max(1, math.ceil(took * fps / SLATE_DRAW_SHARE))
                frame.pts = index
                frame.time_base = fractions.Fraction(1, fps)
                index += 1
                try:
                    made = encoder.encode(frame)
                except (FFmpegError, EncoderFailed) as exc:
                    if not opened.hardware:
                        raise
                    logger.warning(
                        "{} failed on the slate ({}); drawing it in software",
                        opened.name,
                        exc,
                    )
                    encoder.close()
                    opened = open_software(request)
                    encoder = opened.encoder
                    # The software encoder starts on a key frame with its own sets.
                    sets = ParameterSets(codec.nal) if codec.nal is not None else None
                    continue
                for encoded in made:
                    pts = None if encoded.pts is None else encoded.pts / fps
                    payload = packetizer_input(codec, encoded.annex_b)
                    if sets is not None and isinstance(payload, list):
                        shaped = sets.shape(payload)
                        if shaped is None:
                            continue
                        payload = shaped
                    yield Timed(pts, payload)
        finally:
            encoder.close()

    def _picture(self, elapsed: float, pix_fmt: str) -> VideoFrame:
        """A fresh picture, in the encoder's format; a slow draw is then repeated
        for a few frames rather than falling behind the stream."""
        slate = self._slate
        plan = slate.plan()
        picture = slate.draw(elapsed, plan.width, plan.height)
        frame = picture.reformat(width=plan.width, height=plan.height, format="yuv420p")
        return frame if frame.format.name == pix_fmt else frame.reformat(format=pix_fmt)


@final
class SlateSource:
    """Satisfies `MediaSource`; see there."""

    has_audio: bool = False
    seekable: bool = False
    duration: float | None = None

    def __init__(
        self,
        draw: Draw,
        plan: StreamPlan,
        *,
        title: str | None = None,
        bitrate: int = 1_500_000,
        accel: Acceleration = SOFTWARE_ONLY,
    ) -> None:
        self.draw: Draw = draw
        self._plan: StreamPlan = plan
        self.title: str | None = title
        self.bitrate: int = bitrate
        self.profile: str | None = None
        self.accel: Acceleration = accel
        self._codec: VideoCodec | None = None

    @property
    def codec(self) -> VideoCodec:
        if self._codec is None:
            raise RuntimeError("configure() the slate before reading it")
        return self._codec

    def plan(self) -> StreamPlan:
        return self._plan

    def configure(
        self,
        codec: VideoCodec,
        *,
        profile: str | None = None,
        plan: StreamPlan | None = None,
        accel: Acceleration | None = None,
    ) -> "SlateSource":
        self._codec = codec
        self.profile = profile
        if accel is not None:
            self.accel = accel
        if plan is not None:
            self._plan = plan
        return self

    def seek(self, seconds: float) -> float:
        _ = seconds
        raise ValueError("a slate cannot seek")

    def seek_buffered(self, seconds: float) -> float | None:
        _ = seconds
        return None

    @property
    def buffered_until(self) -> float | None:
        return None

    def buffer_bytes(self) -> tuple[int, float] | None:
        return None

    def buffer_complete(self) -> bool:
        return True

    def reader(self, media: str) -> tuple[object, _Reader]:
        if media != "video":
            raise ValueError("a slate has only a picture")
        reader = _Reader(self)
        return reader, reader

    def release(self, source: object) -> None:
        close = getattr(source, "close", None)
        if callable(close):
            _ = close()

    def hold(self) -> None:
        return None

    def unhold(self) -> None:
        return None


def blank(
    width: int, height: int, colour: tuple[int, int, int] = (0, 0, 0)
) -> VideoFrame:
    """A flat picture, for a slate with nothing to say."""
    frame = av.VideoFrame(width, height, "yuv420p")
    y, u, v = _yuv(colour)
    for plane, value in zip(frame.planes, (y, u, v), strict=True):
        plane.update(bytes([value]) * plane.buffer_size)
    return frame


def _yuv(rgb: tuple[int, int, int]) -> tuple[int, int, int]:
    r, g, b = rgb
    y = int(16 + 0.257 * r + 0.504 * g + 0.098 * b)
    u = int(128 - 0.148 * r - 0.291 * g + 0.439 * b)
    v = int(128 + 0.439 * r - 0.368 * g - 0.071 * b)
    return y, u, v
