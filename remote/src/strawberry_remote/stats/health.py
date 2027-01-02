"""A one-word answer to "is the stream holding up?", from cheap counters."""

from collections import deque
from collections.abc import Callable
from typing import Annotated, Literal, final

from strawberry_remote.stats.constants import (
    DROPS_BEFORE_CATCHING_UP,
    HEALTH_SAMPLE_SECONDS,
    HEALTH_WINDOW_SECONDS,
    MISSED_HEARTBEATS,
    SLOW_HEARTBEAT_MS,
)

Health = Literal["smooth", "catching_up", "poor"]


@final
class HealthWatch:
    def __init__(self, clock: Callable[[], float]) -> None:
        self._clock: Callable[[], float] = clock
        self._seen: Annotated[
            deque[tuple[float, int]], "(when, frames dropped so far), oldest first"
        ] = deque()

    def forget(self) -> None:
        self._seen.clear()

    def _recent_drops(self, drops: int) -> int:
        now = self._clock()
        if not self._seen or now - self._seen[-1][0] >= HEALTH_SAMPLE_SECONDS:
            self._seen.append((now, drops))
        while self._seen and now - self._seen[0][0] > HEALTH_WINDOW_SECONDS:
            _ = self._seen.popleft()
        return drops - self._seen[0][1] if self._seen else 0

    def read(
        self,
        *,
        ready: bool,
        buffering: bool,
        drops: int,
        heartbeat_ms: float | None,
        missed_heartbeats: int,
    ) -> Health:
        recent = self._recent_drops(drops)
        slow = heartbeat_ms is not None and heartbeat_ms > SLOW_HEARTBEAT_MS
        if not ready or slow or missed_heartbeats > MISSED_HEARTBEATS:
            return "poor"
        if buffering or recent >= DROPS_BEFORE_CATCHING_UP:
            return "catching_up"
        return "smooth"
