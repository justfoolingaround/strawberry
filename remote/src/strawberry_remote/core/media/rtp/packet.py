"""One RTP packet before it is encrypted."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Annotated

from strawberry_remote.core.media.rtp.header import RtpHeader


@dataclass(frozen=True, slots=True)
class RtpPacket:
    header: RtpHeader
    extension: Annotated[
        bytes, "the header extension block, empty when the stream has none"
    ]
    payload: Annotated[bytes, "the codec's own bytes"]

    def header_bytes(self) -> bytes:
        return self.header.pack()

    def body(self) -> bytes:
        """Everything after the fixed header: extension block, then payload."""
        return self.extension + self.payload

    def __len__(self) -> int:
        return 12 + len(self.extension) + len(self.payload)
