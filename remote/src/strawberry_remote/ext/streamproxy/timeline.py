"""When what a followed stream sends was captured: how far behind live a player is."""

import threading
from bisect import bisect_right
from collections import deque
from typing import final

from strawberry_remote.ext.streamproxy.constants import TIMELINE_SEGMENTS


@final
class Timeline:
    """Seconds into one followed stream, mapped to when they were captured:
    written by the proxy's thread as segments go out, read by the player's."""

    def __init__(self) -> None:
        self._lock: threading.Lock = threading.Lock()
        self._marks: deque[tuple[float, float | None]] = deque(maxlen=TIMELINE_SEGMENTS)
        self._sent: float = 0.0

    def add(self, seconds: float, captured: float | None) -> None:
        """A segment of `seconds` goes out next, its start captured at `captured`."""
        with self._lock:
            self._marks.append((self._sent, captured))
            self._sent += seconds

    def take_back(self, seconds: float) -> None:
        """The segment just added never went out."""
        with self._lock:
            if self._marks:
                _ = self._marks.pop()
                self._sent -= seconds

    def captured_at(self, seconds: float) -> float | None:
        """Unix time the moment `seconds` into the stream was captured, if known."""
        with self._lock:
            starts = [start for start, _ in self._marks]
            at = bisect_right(starts, seconds) - 1
            if at < 0:
                return None
            start, captured = self._marks[at]
        return None if captured is None else captured + (seconds - start)
