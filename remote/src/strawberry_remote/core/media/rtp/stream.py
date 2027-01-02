"""Per-SSRC RTP stream state: the sequence number and the media clock."""

from __future__ import annotations

from typing import final

from strawberry_remote.core.media.rtp.constants import SEQUENCE_MODULO, TIMESTAMP_MODULO
from strawberry_remote.core.media.rtp.header import RtpHeader


@final
class RtpStream:
    """What identifies a stream and how far along it is."""

    def __init__(self, payload_type: int, clock_rate: int, ssrc: int = 0) -> None:
        self.payload_type = payload_type
        self.clock_rate = clock_rate
        self.ssrc = ssrc
        self.sequence = 0
        self.timestamp = 0

    def next_header(self, *, marker: bool, extension: bool) -> RtpHeader:
        """The header for the next packet; consumes one sequence number."""
        self.sequence = (self.sequence + 1) % SEQUENCE_MODULO
        return RtpHeader(
            payload_type=self.payload_type,
            marker=marker,
            sequence=self.sequence,
            timestamp=self.timestamp,
            ssrc=self.ssrc,
            extension=extension,
        )

    def advance(self, ticks: int) -> None:
        """Step the media clock, once per frame."""
        self.timestamp = (self.timestamp + ticks) % TIMESTAMP_MODULO
