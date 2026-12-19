"""RTX: retransmission of lost RTP packets (RFC 4588).

What is cached, in what order, and how much may be replayed. The wire side
stays with the connection, because sending one needs the key and the socket.
"""

import threading
from collections import OrderedDict
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class CachedPacket:
    """One sent video packet, kept so it can be retransmitted."""

    payload: bytes
    timestamp: bytes
    marker: bool


class RtxCache:
    """Bounded, insertion-ordered store of recently sent video packets."""

    def __init__(self, capacity: int) -> None:
        self._capacity: int = capacity
        self._entries: OrderedDict[int, CachedPacket] = OrderedDict()
        self._sequence: int = 0
        self.sent: int = 0

    def record(self, sequence: int, packet: CachedPacket) -> None:
        self._entries[sequence] = packet
        self._entries.move_to_end(sequence)
        while len(self._entries) > self._capacity:
            _ = self._entries.popitem(last=False)

    def get(self, sequence: int) -> "CachedPacket | None":
        return self._entries.get(sequence)

    def next_sequence(self) -> int:
        """Sequence number for the next RTX packet; its own space."""
        self._sequence = (self._sequence + 1) & 0xFFFF
        return self._sequence

    def clear(self) -> None:
        self._entries.clear()

    def __len__(self) -> int:
        return len(self._entries)


class NackGate:
    """Rate-limits how much retransmission one connection may produce."""

    def __init__(self, per_nack: int, per_second: int) -> None:
        self._per_nack: int = per_nack
        self._per_second: int = per_second
        self._lock: threading.Lock = threading.Lock()
        self._window_started: float = 0.0
        self._in_window: int = 0

    def allow(self, now: float, wanted: int) -> int:
        """How many of the `wanted` retransmissions are permitted now."""
        limit = min(wanted, self._per_nack)
        with self._lock:
            if now - self._window_started >= 1.0:
                self._window_started = now
                self._in_window = 0
            room = self._per_second - self._in_window
            granted = max(0, min(limit, room))
            self._in_window += granted
        return granted
