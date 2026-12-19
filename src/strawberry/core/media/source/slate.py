"""A source that draws its own picture, for when there is nothing to play.

A stream that stays open between items needs something to send while the next
one is being resolved or the queue is empty. This is that: a callback is asked
for a picture a few times a second and the result is encoded with the same
encoder, and sent on the same stream, as a file would be. It has no audio of
its own; the playback sends silence for it (`SourceSwitch`).
"""

import fractions
import threading
from collections.abc import Callable, Iterator
from typing import final

import av
from av.video.frame import VideoFrame

from strawberry.common.logs import get_logger
from strawberry.core.media.codecs.specs import VideoCodec
from strawberry.core.media.encode.video import open_video_encoder, packetizer_input
from strawberry.core.media.frames import Timed, VideoPayload
from strawberry.core.media.source.types import StreamPlan
from strawberry.core.media.typed_av import as_video_encoder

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
        encoder, _ = open_video_encoder(
            codec,
            width=plan.width,
            height=plan.height,
            framerate=fps,
            time_base=fractions.Fraction(1, fps),
            bitrate=min(plan.bitrate, slate.bitrate),
            bitrate_max=min(plan.bitrate_max, slate.bitrate * 2),
            profile=slate.profile,
        )
        index = 0
        try:
            while not self._closed.is_set():
                picture = slate.draw(index / fps, plan.width, plan.height)
                frame = picture.reformat(
                    width=plan.width, height=plan.height, format="yuv420p"
                )
                frame.pts = index
                frame.time_base = fractions.Fraction(1, fps)
                index += 1
                for packet in as_video_encoder(encoder).encode(frame):
                    pts = None if packet.pts is None else packet.pts / fps
                    yield Timed(pts, packetizer_input(codec, bytes(packet)))
        finally:
            with_contextless_close(encoder)


def with_contextless_close(encoder: object) -> None:
    close = getattr(encoder, "close", None)
    if callable(close):
        _ = close()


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
    ) -> None:
        self.draw: Draw = draw
        self._plan: StreamPlan = plan
        self.title: str | None = title
        self.bitrate: int = bitrate
        self.profile: str | None = None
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
        extra_args: tuple[str, ...] = (),
        plan: StreamPlan | None = None,
    ) -> "SlateSource":
        _ = extra_args
        self._codec = codec
        self.profile = profile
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
