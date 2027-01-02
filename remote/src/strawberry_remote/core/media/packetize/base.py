"""What every packetizer is: a frame in, RTP payloads out.

A packetizer knows its codec's payload format and nothing else. It does not
number packets, build headers, encrypt, send, or hold a connection - that is
`RtpSender`'s job - so it can be called with a frame and a byte budget and
its output compared to the RFC without any other machinery.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Annotated, ClassVar, TypeVar

from strawberry_remote.core.media.frames import Frame, Media

F = TypeVar("F", bound=Frame)


class Packetizer(ABC):
    codec: Annotated[
        ClassVar[str], "the codec's name as Discord spells it ('H264', 'opus')"
    ]
    media: ClassVar[Media]
    clock_rate: Annotated[ClassVar[int], "RTP clock rate in Hz"] = 90000
    marks_frame_end: Annotated[
        ClassVar[bool], "whether the last packet of a frame carries the RTP marker bit"
    ] = True

    @abstractmethod
    def packetize(self, frame: Frame, budget: int) -> list[bytes]:
        """The RTP payloads for `frame`, each at most `budget` bytes."""

    def describe(self, payload: bytes) -> str:
        """What the payload is, in the codec's own terms (`--dump-rtp`)."""
        return f"opaque {len(payload)}B"

    def is_keyframe(self, frame: Frame) -> bool:
        """Whether `frame` is a random access point, as it will be sent."""
        _ = frame
        return False

    def ticks(self, fps: float) -> int:
        """RTP clock ticks one frame advances the timestamp by."""
        return int(self.clock_rate / fps)

    def expect(self, frame: Frame, kind: type[F]) -> F:
        """`frame` as `kind`, or an error naming the packetizer that refused it."""
        if not isinstance(frame, kind):
            got = type(frame).__name__
            raise TypeError(f"{type(self).__name__} takes a {kind.__name__}, got {got}")
        return frame
