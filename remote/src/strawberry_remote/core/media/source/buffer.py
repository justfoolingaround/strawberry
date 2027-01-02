"""A read-ahead buffer between a decoder and the thread that sends."""

import threading
import time
from collections import deque
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Annotated, Protocol, final

from strawberry_remote.core.media.frames import Timed, VideoPayload
from strawberry_remote.core.media.source.cancel import ReadCancelled, given_up
from strawberry_remote.core.media.source.constants import (
    HARD_LIMIT_FACTOR,
    RATE_WINDOW_SECONDS,
    WAKE_SECONDS,
)
from strawberry_remote.core.media.source.errors import SourceFailed


def _size(payload: VideoPayload) -> int:
    if isinstance(payload, bytes):
        return len(payload)
    return sum(len(part) for part in payload)


@dataclass(frozen=True, slots=True)
class Entry[T: VideoPayload]:
    pts: float | None
    payload: T
    key: Annotated[bool, "can be started from (a keyframe; every audio packet is)"] = (
        True
    )
    size: Annotated[int, "bytes it carries on the wire"] = 0


@dataclass(frozen=True, slots=True)
class Landing:
    """Where a seek inside the buffer would put the reader."""

    index: int
    pts: float


class Peer(Protocol):
    """What a buffer asks of the one it is paired with."""

    def running_dry(self) -> bool: ...


@final
class FrameBuffer[T: VideoPayload]:
    def __init__(
        self,
        *,
        rate: float,
        ahead: float,
        behind: float = 0.0,
        drop_oldest: bool = False,
        lock: threading.Condition | None = None,
    ) -> None:
        self._cond = lock or threading.Condition()
        self._entries: deque[Entry[T]] = deque()
        self._base = 0
        self._cursor = 0
        self._ahead_limit = max(2, round(rate * ahead))
        self._behind_limit = max(0, round(rate * behind))
        self._drop_oldest = drop_oldest
        self._ended = False
        self._stopped = False
        self._read_pts: Annotated[
            float | None, "media time of the newest entry handed to the reader"
        ] = None
        self._failure: Annotated[
            BaseException | None, "why the producer ended early, if it failed"
        ] = None
        self._peer: Peer | None = None
        self.dropped = 0
        self._made: Annotated[
            deque[tuple[float, int]],
            "(when, bytes made so far), for the rate it is being filled at",
        ] = deque()
        self._made_bytes = 0

    def pair(self, other: Peer) -> None:
        """Let this buffer's producer run past its limit while `other` is empty."""
        self._peer = other

    @property
    def lock(self) -> threading.Condition:
        return self._cond

    def _has_room(self) -> bool:
        ahead = self._ahead()
        if ahead < self._ahead_limit:
            return True
        return ahead < self._ahead_limit * HARD_LIMIT_FACTOR and self._peer_starving()

    @property
    def complete(self) -> bool:
        """Nothing more will come in until it is read: the producer ended or
        failed, or the buffer is full (a `put` would wait)."""
        with self._cond:
            if self._ended or self._stopped:
                return True
            return not self._drop_oldest and not self._has_room()

    def put(self, pts: float | None, payload: T, key: bool = True) -> None:
        with self._cond:
            while not self._stopped:
                if self._has_room():
                    break
                if self._drop_oldest:
                    del self._entries[self._cursor - self._base]
                    self.dropped += 1
                    break
                _ = self._cond.wait(WAKE_SECONDS)
            if self._stopped:
                return
            size = _size(payload)
            self._entries.append(Entry(pts, payload, key, size))
            self._made_bytes += size
            now = time.monotonic()
            self._made.append((now, self._made_bytes))
            while self._made and now - self._made[0][0] > RATE_WINDOW_SECONDS:
                _ = self._made.popleft()
            self._trim()
            self._cond.notify_all()

    def end(self) -> None:
        """No more will come; a reader that has caught up is told so."""
        with self._cond:
            self._ended = True
            self._cond.notify_all()

    def fail(self, failure: BaseException) -> None:
        """No more will come, because of `failure`: a reader that has caught up
        gets `SourceFailed` instead of the quiet end of a finished source."""
        with self._cond:
            if self._failure is None:
                self._failure = failure
            self._ended = True
            self._cond.notify_all()

    @property
    def read_until(self) -> float | None:
        """Media time of the newest entry the reader has taken, if timed."""
        with self._cond:
            return self._read_pts

    @property
    def failure(self) -> BaseException | None:
        with self._cond:
            return self._failure

    def stop(self) -> None:
        """Wake everyone and make `put` a no-op and `get` return None."""
        with self._cond:
            self._stopped = True
            self._cond.notify_all()

    def get(self) -> Entry[T] | None:
        """The next entry, waiting for one; None once drained, `SourceFailed` if the
        producer failed, and `ReadCancelled` for a wait given up on (`cancel`)."""
        with self._cond:
            while True:
                if self._stopped:
                    return None
                if given_up():
                    # before taking one: a stale reader must not eat a new run's
                    raise ReadCancelled
                if self._cursor - self._base < len(self._entries):
                    entry = self._entries[self._cursor - self._base]
                    self._cursor += 1
                    if entry.pts is not None:
                        self._read_pts = entry.pts
                    self._trim()
                    self._cond.notify_all()
                    return entry
                if self._failure is not None:
                    raise SourceFailed(str(self._failure)) from self._failure
                if self._ended:
                    return None
                _ = self._cond.wait(WAKE_SECONDS)

    def iter_timed(self) -> Iterator[Timed[T]]:
        while (entry := self.get()) is not None:
            yield Timed(entry.pts, entry.payload)

    def _ahead(self) -> int:
        return len(self._entries) - (self._cursor - self._base)

    def running_dry(self) -> bool:
        """Still being fed, with nothing left to read. The caller holds the
        lock the paired buffers share."""
        return not self._ended and self._ahead() == 0

    def _peer_starving(self) -> bool:
        return self._peer is not None and self._peer.running_dry()

    def _trim(self) -> None:
        while self._cursor - self._base > self._behind_limit:
            _ = self._entries.popleft()
            self._base += 1

    @property
    def buffered_ahead(self) -> int:
        with self._cond:
            return self._ahead()

    @property
    def bytes_ahead(self) -> int:
        """Bytes made and not yet read."""
        with self._cond:
            first = self._cursor - self._base
            return sum(e.size for i, e in enumerate(self._entries) if i >= first)

    def fill_rate(self) -> float:
        """Bytes per second it has been made at, lately (0 if nothing was)."""
        with self._cond:
            if len(self._made) < 2:
                return 0.0
            (t0, b0), (t1, b1) = self._made[0], self._made[-1]
            span = max(t1 - t0, 1e-3)
            span = max(span, time.monotonic() - t0)
            return (b1 - b0) / span

    @property
    def buffered_until(self) -> float | None:
        """Media time of the newest entry held, or None if empty/untimed."""
        with self._cond:
            return self._entries[-1].pts if self._entries else None

    @property
    def oldest(self) -> float | None:
        with self._cond:
            return self._entries[0].pts if self._entries else None

    def plan(self, target: float, *, snap: float) -> Landing | None:
        """Where `target` would land: the nearest entry that can be started from."""
        with self._cond:
            best: tuple[float, int, float] | None = None
            for offset, entry in enumerate(self._entries):
                if not entry.key or entry.pts is None:
                    continue
                distance = abs(entry.pts - target)
                rank = distance + (0.0 if entry.pts <= target else 1e-6)
                if distance <= snap and (best is None or rank < best[0]):
                    best = (rank, self._base + offset, entry.pts)
            if best is None:
                return None
            return Landing(best[1], best[2])

    def plan_at(self, pts: float) -> Landing | None:
        """The first entry at or after `pts` (less half an interval of slack)."""
        with self._cond:
            for offset, entry in enumerate(self._entries):
                if entry.pts is not None and entry.pts >= pts - 1e-3:
                    return Landing(self._base + offset, entry.pts)
            return None

    def holds(self, landing: Landing) -> bool:
        """Whether `landing` is still inside what is kept (not trimmed since)."""
        with self._cond:
            index = landing.index
            return self._base <= index <= self._base + len(self._entries)

    def move_to(self, landing: Landing) -> bool:
        """Put the reader at `landing`. False if it has since been trimmed."""
        with self._cond:
            index = landing.index
            if not self.holds(landing):
                return False
            self._cursor = index
            self._cond.notify_all()
            return True
