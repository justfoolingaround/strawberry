"""The fixed RTP header (RFC 3550 section 5.1)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Annotated, NamedTuple

from strawberry_remote.core.media.rtp.constants import (
    FIXED,
)


class _FixedFields(NamedTuple):
    """The twelve bytes every RTP packet starts with, as they are on the wire."""

    first_byte: int
    second_byte: int
    sequence: int
    timestamp: int
    ssrc: int


@dataclass(frozen=True, slots=True)
class RtpHeader:
    payload_type: int
    marker: bool
    sequence: int
    timestamp: int
    ssrc: int
    extension: Annotated[
        bool, "the extension bit: an extension block follows the fixed header"
    ] = False

    def pack(self) -> bytes:
        return FIXED.pack(
            0x80 | (0x10 if self.extension else 0x00),
            self.payload_type | (0x80 if self.marker else 0x00),
            self.sequence,
            self.timestamp,
            self.ssrc,
        )

    @classmethod
    def unpack(cls, data: bytes) -> RtpHeader:
        fields = _FixedFields._make(FIXED.unpack_from(data))
        return cls(
            payload_type=fields.second_byte & 0x7F,
            marker=bool(fields.second_byte & 0x80),
            sequence=fields.sequence,
            timestamp=fields.timestamp,
            ssrc=fields.ssrc,
            extension=bool(fields.first_byte & 0x10),
        )
