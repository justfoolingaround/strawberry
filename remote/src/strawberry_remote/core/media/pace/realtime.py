"""Pacing a source to wall-clock time."""

from __future__ import annotations

import fractions
import time
from typing import Annotated, final

from strawberry_remote.core.media.pace.constants import STALL_SECONDS


@final
class RealtimePacer:
    """Hold the decode loop to real time, by the clock rather than by the queue."""

    def __init__(self, rate: float | fractions.Fraction, speed: float = 1.0) -> None:
        self._interval: float = 1.0 / float(rate) if rate else 0.0
        self._speed: Annotated[
            float,
            "how many times real time the loop may run",
        ] = max(1.0, speed)
        self._origin: float | None = None
        self._media_origin: float | None = None
        self._count: int = 0
        self._last_elapsed: float = 0.0

    def tick(self, media_seconds: float | None = None) -> None:
        """Wait until this frame is due; never blocks for long."""
        if self._interval <= 0:
            return
        now = time.perf_counter()
        if self._origin is None:
            self._origin = now
            self._media_origin = media_seconds
        if media_seconds is None:
            self._count += 1
            elapsed = self._interval * self._count
        else:
            if self._media_origin is None:
                self._media_origin = media_seconds
            elapsed = media_seconds - self._media_origin
            elapsed = max(elapsed, self._last_elapsed)
            self._last_elapsed = elapsed

        delay = self._origin + elapsed / self._speed - now
        if delay > 0:
            time.sleep(min(delay, self._interval))
            return
        if -delay > max(self._interval, STALL_SECONDS):
            self._origin = now
            self._media_origin = media_seconds
            self._last_elapsed = 0.0
