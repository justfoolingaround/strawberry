"""H.264 (RFC 6184) and H.265 (RFC 7798) RTP: NAL units, single or fragmented."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Annotated, ClassVar, final, override

from strawberry_remote.common.bitstream.fragment import split_for_fragments
from strawberry_remote.core.media.codecs.specs import NalSpec
from strawberry_remote.core.media.frames import AccessUnit, Frame, Media
from strawberry_remote.core.media.packetize.base import Packetizer


class NalPacketizer(Packetizer, ABC):
    """A NAL unit that fits goes out whole; a larger one is fragmented."""

    media: ClassVar[Media] = "video"
    FU_TYPE: Annotated[ClassVar[int], "the NAL type that marks a fragmentation unit"]

    spec: NalSpec

    def __init__(self, spec: NalSpec) -> None:
        self.spec = spec

    @override
    def packetize(self, frame: Frame, budget: int) -> list[bytes]:
        payloads: list[bytes] = []
        for nalu in self.expect(frame, AccessUnit).nalus:
            if len(nalu) <= budget:
                payloads.append(nalu)
            else:
                payloads.extend(self.fragment(nalu, budget))
        return payloads

    @abstractmethod
    def fragment(self, nalu: bytes, budget: int) -> list[bytes]:
        """Split one oversized NAL unit into fragmentation-unit payloads."""

    @override
    def is_keyframe(self, frame: Frame) -> bool:
        """An IDR/IRAP slice *and* the parameter sets in front of it, so the
        unit decodes standing alone."""
        types = {self.spec.type(nalu) for nalu in self.expect(frame, AccessUnit).nalus}
        return self.spec.parameter_set_types <= types and bool(
            self.spec.keyframe_types & types
        )

    def _fragments(self, prefix: bytes, nal_type: int, data: bytes, budget: int):
        """Prefix each fragment with `prefix` and an S/E/type FU header."""
        pieces = split_for_fragments(data, budget - len(prefix) - 1)
        last = len(pieces) - 1
        out: list[bytes] = []
        for index, piece in enumerate(pieces):
            flags = 0x80 if index == 0 else (0x40 if index == last else 0x00)
            out.append(prefix + bytes((flags | nal_type,)) + piece)
        return out


@final
class H264Packetizer(NalPacketizer):
    """FU-A: an indicator carrying F and NRI, then S|E|R|type, then the data."""

    codec: ClassVar[str] = "H264"
    FU_TYPE: ClassVar[int] = 28

    @override
    def fragment(self, nalu: bytes, budget: int) -> list[bytes]:
        header = nalu[0]
        indicator = bytes(((header & 0xE0) | self.FU_TYPE,))
        return self._fragments(indicator, header & 0x1F, nalu[1:], budget)

    @override
    def describe(self, payload: bytes) -> str:
        if not payload:
            return "empty"
        nal_type = payload[0] & 0x1F
        if nal_type != self.FU_TYPE:
            return f"single type={nal_type}"
        if len(payload) < 2:
            return "FU-A truncated"
        return (
            f"FU-A start={payload[1] >> 7} end={(payload[1] >> 6) & 1} "
            f"type={payload[1] & 0x1F}"
        )


@final
class H265Packetizer(NalPacketizer):
    """FU: a two byte payload header of type 49, then S|E|type, then the data."""

    codec: ClassVar[str] = "H265"
    FU_TYPE: ClassVar[int] = 49

    @override
    def fragment(self, nalu: bytes, budget: int) -> list[bytes]:
        indicator = bytes(((nalu[0] & 0x81) | (self.FU_TYPE << 1), nalu[1]))
        return self._fragments(indicator, (nalu[0] >> 1) & 0x3F, nalu[2:], budget)

    @override
    def describe(self, payload: bytes) -> str:
        if not payload:
            return "empty"
        nal_type = (payload[0] >> 1) & 0x3F
        if nal_type != self.FU_TYPE:
            return f"single type={nal_type}"
        if len(payload) < 3:
            return "FU truncated"
        return (
            f"FU start={payload[2] >> 7} end={(payload[2] >> 6) & 1} "
            f"type={payload[2] & 0x3F} layer={(payload[1] >> 1) & 0x3F} "
            f"tid={(payload[1] & 7) + 1}"
        )
