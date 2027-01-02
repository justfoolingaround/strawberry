"""Typed state for the send path: accounting, RTCP feedback and the RTX cache."""

from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from typing import NotRequired, TypedDict

from strawberry_remote.core.transport.constants import (
    HEARTBEAT_SMOOTHING,
    MEDIA_TYPES,
    MILLISECONDS,
)


class CodecAdvertisement(TypedDict):
    """One entry of the codec list sent in select_protocol."""

    name: str
    type: str
    priority: int
    clockRate: int
    payload_type: int
    rtx_payload_type: NotRequired[int]
    encode: NotRequired[bool]
    decode: NotRequired[bool]


@dataclass
class MediaCounters:
    """Cumulative send totals for one media type."""

    packets: int = 0
    bytes: int = 0
    frames: int = 0
    _last_packets: int = 0
    _last_bytes: int = 0
    _last_frames: int = 0

    def note_packet(self, size: int) -> None:
        self.packets += 1
        self.bytes += size

    def note_frame(self) -> None:
        self.frames += 1

    def since_last_report(self) -> tuple[int, int, int]:
        """(packets, bytes, frames) since the previous snapshot."""
        return (
            self.packets - self._last_packets,
            self.bytes - self._last_bytes,
            self.frames - self._last_frames,
        )

    def take_snapshot(self) -> None:
        self._last_packets = self.packets
        self._last_bytes = self.bytes
        self._last_frames = self.frames


class SendStats:
    """Per-media accounting, keyed by media name."""

    def __init__(self) -> None:
        self._counters: dict[str, MediaCounters] = {
            name: MediaCounters() for name in MEDIA_TYPES
        }

    def for_media(self, media: str) -> MediaCounters:
        return self._counters.setdefault(media, MediaCounters())

    def note_packet(self, media: str, size: int) -> None:
        self.for_media(media).note_packet(size)

    def note_frame(self, media: str) -> None:
        self.for_media(media).note_frame()

    def since_last_report(self, media: str) -> tuple[int, int, int]:
        return self.for_media(media).since_last_report()

    def take_snapshot(self) -> None:
        for counters in self._counters.values():
            counters.take_snapshot()

    def frames(self, media: str) -> int:
        return self.for_media(media).frames


class FeedbackCounters:
    """Counts of RTCP feedback, labelled by kind and sender."""

    def __init__(self) -> None:
        self._counts: Counter[str] = Counter()

    def note(self, label: str) -> None:
        self._counts[label] += 1

    def drain(self) -> dict[str, int]:
        """Return the counts and reset, for one periodic report."""
        snapshot = dict(self._counts)
        self._counts.clear()
        return snapshot

    def __len__(self) -> int:
        return sum(self._counts.values())


@dataclass
class ReportWindow:
    """The periodic "sent N packets" summary."""

    clock: "Callable[[], float]"
    at_start: float = 0.0
    at: float = 0.0

    def __post_init__(self) -> None:
        self.at = float(self.clock())
        if not self.at_start:
            self.at_start = self.at

    def due(self, interval: float) -> bool:
        return float(self.clock()) - self.at >= interval

    def since(self) -> float:
        return max(float(self.clock()) - self.at_start, 1.0)

    def restart(self) -> None:
        self.at_start = float(self.clock())
        self.at = self.at_start


@dataclass(frozen=True, slots=True)
class HeartbeatReading:
    """How the voice websocket's heartbeat has been doing."""

    sent: int
    acked: int
    last_ms: float | None
    average_ms: float | None
    worst_ms: float | None


class HeartbeatStats:
    """Round-trip time of the websocket heartbeat, from beat to ACK."""

    def __init__(self, clock: Callable[[], float]) -> None:
        self._clock: Callable[[], float] = clock
        self._beat_at: float | None = None
        self._sent: int = 0
        self._acked: int = 0
        self._last: float | None = None
        self._average: float | None = None
        self._worst: float | None = None

    def beat(self) -> None:
        self._beat_at = self._clock()
        self._sent += 1

    def ack(self) -> None:
        if self._beat_at is None:
            return
        elapsed = (self._clock() - self._beat_at) * MILLISECONDS
        self._beat_at = None
        self._acked += 1
        self._last = elapsed
        self._worst = elapsed if self._worst is None else max(self._worst, elapsed)
        self._average = (
            elapsed
            if self._average is None
            else self._average + (elapsed - self._average) * HEARTBEAT_SMOOTHING
        )

    def reading(self) -> HeartbeatReading:
        return HeartbeatReading(
            self._sent, self._acked, self._last, self._average, self._worst
        )


@dataclass(frozen=True, slots=True)
class FeedbackTotals:
    """What the viewers have asked of us over the connection's life."""

    nack_messages: int = 0
    nack_requested: int = 0
    nack_answered: int = 0
    pli: int = 0
    fir: int = 0
    other: int = 0


@dataclass(frozen=True, slots=True)
class MediaTotals:
    frames: int
    packets: int
    bytes: int


@dataclass(frozen=True, slots=True)
class ConnectionSnapshot:
    """Everything worth reading off one media connection, at one moment."""

    heartbeat: HeartbeatReading
    video: MediaTotals
    audio: MediaTotals
    feedback: FeedbackTotals
    rtx_resent: int
    rtx_cached: int
    seconds_open: float
