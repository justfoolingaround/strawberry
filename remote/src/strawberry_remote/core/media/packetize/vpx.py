"""VP8 (RFC 7741) and VP9 (RFC 9628) RTP.

Neither codec has framing of its own, so a frame is one blob sliced to the
budget, with a payload descriptor in front of every slice.
"""

from __future__ import annotations

import struct
from abc import ABC, abstractmethod
from typing import Annotated, ClassVar, final, override

from strawberry_remote.common.bitstream.fragment import partition
from strawberry_remote.core.media.frames import Frame, FrameData, Media
from strawberry_remote.core.media.packetize.base import Packetizer


class VpxPacketizer(Packetizer, ABC):
    media: ClassVar[Media] = "video"

    @override
    def packetize(self, frame: Frame, budget: int) -> list[bytes]:
        wire = self.expect(frame, FrameData)
        slices = list(partition(wire.data, budget - self.descriptor_room()))
        return self.with_descriptors(wire, slices)

    @abstractmethod
    def descriptor_room(self) -> int:
        """Bytes the widest descriptor takes, so a slice plus it fits."""

    @abstractmethod
    def with_descriptors(self, frame: FrameData, slices: list[bytes]) -> list[bytes]:
        """Prepend each slice's payload descriptor."""


@final
class VP8Packetizer(VpxPacketizer):
    """Four byte descriptor: X, S on the frame's first packet, a control byte."""

    codec: ClassVar[str] = "VP8"
    CONTROL_PICTURE_ID: ClassVar[int] = 0x80
    DESCRIPTOR_SIZE: ClassVar[int] = 4

    picture_id: int

    def __init__(self) -> None:
        self.picture_id = 0

    @override
    def descriptor_room(self) -> int:
        return self.DESCRIPTOR_SIZE

    @override
    def with_descriptors(self, frame: FrameData, slices: list[bytes]) -> list[bytes]:
        picture = ((self.picture_id & 0x7FFF) | 0x8000).to_bytes(2, "big")
        self.picture_id = (self.picture_id + 1) & 0x7FFF
        return [
            bytes((0x80 | (0x10 if index == 0 else 0x00), self.CONTROL_PICTURE_ID))
            + picture
            + piece
            for index, piece in enumerate(slices)
        ]


@final
class VP9Packetizer(VpxPacketizer):
    """One byte descriptor ahead of every packet."""

    codec: ClassVar[str] = "VP9"

    P_INTER: ClassVar[int] = 0x40
    B_START: ClassVar[int] = 0x08
    E_END: ClassVar[int] = 0x04
    V_SS: ClassVar[int] = 0x02
    SS_ONE_LAYER_RESOLUTION: ClassVar[int] = 0x10
    SS_SIZE: Annotated[ClassVar[int], "SS byte + 16 bit width + 16 bit height"] = 5

    def __init__(self) -> None:
        self.resolution: tuple[int, int] | None = None

    @override
    def descriptor_room(self) -> int:
        return 1 + (self.SS_SIZE if self.resolution else 0)

    @staticmethod
    def is_inter_frame(frame: bytes) -> bool:
        """frame_type from the VP9 uncompressed header."""
        first = frame[0]
        profile = ((first >> 4) & 1) << 1 | ((first >> 5) & 1)
        # profile 3 has a reserved bit ahead of show_existing_frame and frame_type
        return bool((first >> (1 if profile == 3 else 2)) & 1)

    @override
    def with_descriptors(self, frame: FrameData, slices: list[bytes]) -> list[bytes]:
        header = frame.plain or frame.data
        is_inter = bool(header) and self.is_inter_frame(header)
        inter = self.P_INTER if is_inter else 0
        last = len(slices) - 1
        out: list[bytes] = []
        for index, piece in enumerate(slices):
            value = inter
            if index == 0:
                value |= self.B_START
            if index == last:
                value |= self.E_END
            if self.resolution:
                width, height = self.resolution
                ss = bytes((self.SS_ONE_LAYER_RESOLUTION,)) + struct.pack(
                    ">HH", width, height
                )
                out.append(bytes((value | self.V_SS,)) + ss + piece)
            else:
                out.append(bytes((value,)) + piece)
        return out
