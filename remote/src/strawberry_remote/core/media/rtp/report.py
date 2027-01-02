"""RTCP Sender Report bookkeeping (RFC 3550 section 6.4.1)."""

from __future__ import annotations

import time
from typing import final

from strawberry_remote.core.media.feedback.rtcp import sender_report


@final
class SenderReports:
    """Counts what a stream has sent and says when a report is due."""

    def __init__(self, clock_rate: int) -> None:
        self.clock_rate = clock_rate
        self.packets = 0
        self.octets = 0
        self.last_packet_ms = 0
        self._last_second = -1

    def note_sent(self, size: int) -> None:
        self.packets += 1
        self.octets += size
        self.last_packet_ms = int(time.time() * 1000)

    def due(self, timestamp: int) -> bool:
        return timestamp // self.clock_rate > self._last_second

    def build(self, ssrc: int, timestamp: int, wall_ms: int | None = None) -> bytes:
        """A plaintext report; marks this media second as reported."""
        self._last_second = timestamp // self.clock_rate
        return sender_report(
            ssrc,
            timestamp,
            self.packets,
            self.octets,
            self.last_packet_ms if wall_ms is None else wall_ms,
        )
