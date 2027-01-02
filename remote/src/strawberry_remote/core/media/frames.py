"""What an encoder hands to the send path, as typed values.

A frame used to travel as "a list of NAL units, or one bytes, depending on the
codec", and every stage had to guess which. These two classes make the shape
part of the type: H.26x is an `AccessUnit`, everything else a `FrameData`.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from strawberry_remote.core.media.containers.annexb import split_annex_b
from strawberry_remote.core.media.containers.constants import ANNEX_B_START_CODE

Media = Literal["audio", "video"]


@dataclass(frozen=True, slots=True)
class AccessUnit:
    """One H.26x access unit: NAL units, start codes stripped."""

    nalus: tuple[bytes, ...]

    @classmethod
    def from_annex_b(cls, data: bytes) -> AccessUnit:
        return cls(tuple(split_annex_b(data)))

    def to_annex_b(self) -> bytes:
        return b"".join(ANNEX_B_START_CODE + nalu for nalu in self.nalus)

    def __len__(self) -> int:
        return sum(len(nalu) for nalu in self.nalus)


@dataclass(frozen=True, slots=True)
class FrameData:
    """One frame that has no internal framing on the wire."""

    data: bytes
    plain: bytes = b""

    def __len__(self) -> int:
        return len(self.data)


Frame = AccessUnit | FrameData

VideoPayload = list[bytes] | bytes


@dataclass(frozen=True, slots=True)
class Timed[T]:
    """A payload and *when in the media* it belongs."""

    pts: float | None
    payload: T
