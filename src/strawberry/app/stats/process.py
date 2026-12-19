"""What this process costs: CPU, memory, threads, and how late the loop runs."""

import asyncio
import os
import threading
import time
from collections.abc import Callable
from pathlib import Path

from strawberry.app.stats.constants import (
    BYTES_PER_MEGABYTE,
    LAG_INTERVAL_SECONDS,
    MILLISECONDS,
    PAGE_SIZE_FALLBACK,
    PERCENT,
    STATM_PATH,
)
from strawberry.app.stats.models import ProcessOut


def _resident_megabytes() -> float | None:
    try:
        pages = int(Path(STATM_PATH).read_text().split()[1])
    except (OSError, IndexError, ValueError):
        return None
    page = os.sysconf("SC_PAGE_SIZE") if hasattr(os, "sysconf") else PAGE_SIZE_FALLBACK
    return pages * page / BYTES_PER_MEGABYTE


class LoopLag:
    """The worst lateness of a timer on the event loop since it was last read."""

    def __init__(self) -> None:
        self._worst: float = 0.0
        self._handle: asyncio.TimerHandle | None = None
        self._expected: float = 0.0
        self._loop: asyncio.AbstractEventLoop | None = None

    def start(self, loop: asyncio.AbstractEventLoop) -> None:
        if self._handle is not None:
            return
        self._loop = loop
        self._arm()

    def stop(self) -> None:
        if self._handle is not None:
            self._handle.cancel()
            self._handle = None

    def _arm(self) -> None:
        assert self._loop is not None
        self._expected = self._loop.time() + LAG_INTERVAL_SECONDS
        self._handle = self._loop.call_later(LAG_INTERVAL_SECONDS, self._tick)

    def _tick(self) -> None:
        assert self._loop is not None
        self._worst = max(self._worst, self._loop.time() - self._expected)
        self._arm()

    def take_worst_ms(self) -> float:
        worst, self._worst = self._worst, 0.0
        return worst * MILLISECONDS


class ProcessMeter:
    def __init__(
        self,
        lag: LoopLag,
        clock: Callable[[], float] = time.monotonic,
        cpu: Callable[[], float] = time.process_time,
    ) -> None:
        self._lag: LoopLag = lag
        self._clock: Callable[[], float] = clock
        self._cpu: Callable[[], float] = cpu
        self._at: float = clock()
        self._used: float = cpu()

    def read(self) -> ProcessOut:
        now, used = self._clock(), self._cpu()
        elapsed = now - self._at
        share = (used - self._used) / elapsed * PERCENT if elapsed > 0 else 0.0
        self._at, self._used = now, used
        return ProcessOut(
            cpu_percent=round(share, 1),
            memory_mb=_resident_megabytes(),
            threads=threading.active_count(),
            loop_lag_ms=round(self._lag.take_worst_ms(), 1),
        )
