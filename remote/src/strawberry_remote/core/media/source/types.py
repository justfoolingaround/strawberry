"""Shapes shared inside the sources package.

PyAV's stubs leave `Packet`'s stream parameter unsolved on `encode`, `decode`
and `filter`, so the results read as partially unknown. These protocols are
the same calls with the parameter spelled out.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import TYPE_CHECKING, Protocol

from av import Packet, VideoFrame
from av.stream import Stream

from strawberry_remote.core.media.frames import Timed, VideoPayload

if TYPE_CHECKING:
    from strawberry_remote.core.media.accel.models import Acceleration
    from strawberry_remote.core.media.codecs.specs import VideoCodec


class FrameOverlay(Protocol):
    """Draws on a frame about to be encoded, given its media time in seconds."""

    def __call__(self, frame: VideoFrame, seconds: float | None) -> VideoFrame: ...


class PacketReader(Protocol):
    """One side (video or audio) of a `PyAVSource`, as the senders consume it."""

    def iter_packets(self) -> Iterator[VideoPayload]: ...

    def iter_timed(self) -> Iterator[Timed[VideoPayload]]:
        """The same payloads with the time each one belongs at."""
        ...

    def close(self) -> None: ...


class Encoder[F](Protocol):
    def encode(self, frame: F | None = None, /) -> list[Packet[Stream]]: ...


class Decoder[F](Protocol):
    def decode[S: Stream](self, packet: Packet[S] | None = None, /) -> list[F]: ...


class PacketFilter(Protocol):
    def filter[S: Stream](
        self, packet: Packet[S] | None, /
    ) -> list[Packet[Stream]]: ...


class StreamPlan(Protocol):
    """The numbers a stream is announced and encoded with (`VideoPlan`)."""

    @property
    def width(self) -> int: ...
    @property
    def height(self) -> int: ...
    @property
    def fps(self) -> int: ...
    @property
    def bitrate(self) -> int: ...
    @property
    def bitrate_max(self) -> int: ...


class MediaSource(Protocol):
    """What a playback needs of a source: `Source` is one, and so is anything
    else that can hand its tracks timed payloads (a generated slate)."""

    @property
    def has_audio(self) -> bool: ...
    @property
    def seekable(self) -> bool: ...
    @property
    def duration(self) -> float | None: ...
    @property
    def title(self) -> str | None: ...

    def plan(self) -> StreamPlan: ...
    def configure(
        self,
        codec: VideoCodec,
        *,
        profile: str | None = None,
        plan: StreamPlan | None = None,
        accel: Acceleration | None = None,
    ) -> object: ...
    def seek(self, seconds: float) -> float: ...
    def seek_buffered(self, seconds: float) -> float | None:
        """Seek inside what is already buffered; None if it is not (or nothing
        is buffered), when the source has to be reopened with `seek`."""
        ...

    @property
    def buffered_until(self) -> float | None:
        """How far into the media what is ready to send reaches; None for a
        source that does not read ahead."""
        ...

    def buffer_bytes(self) -> tuple[int, float] | None:
        """Bytes made and waiting, and the rate they are being made at; None for
        a source that does not read ahead."""
        ...

    def buffer_complete(self) -> bool:
        """Nothing more will come into the buffer until it is read (the source
        ended, failed or filled it); True for one that does not read ahead."""
        ...

    def reader(self, media: str) -> tuple[object, PacketReader]: ...
    def release(self, source: object) -> None: ...

    def hold(self) -> None:
        """Keep what is buffered when the readers let go, until `unhold`."""
        ...

    def unhold(self) -> None: ...
