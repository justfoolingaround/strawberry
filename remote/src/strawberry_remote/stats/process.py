"""What this process costs: CPU, memory, threads, and how late the loop runs."""

import asyncio
import threading
import time
from collections.abc import Callable
from typing import cast

import psutil

from strawberry_remote.stats.constants import (
    BUSIEST_THREADS,
    BYTES_PER_MEGABYTE,
    LAG_INTERVAL_SECONDS,
    MILLISECONDS,
    MIN_THREAD_PERCENT,
    PERCENT,
    THREAD_NAME_FILE,
)
from strawberry_remote.stats.models import ProcessOut, ThreadOut

_SELF = psutil.Process()


def _resident_megabytes() -> float | None:
    try:
        resident = int(cast("int", _SELF.memory_info().rss))
        return resident / BYTES_PER_MEGABYTE
    except psutil.Error:
        return None


def _thread_name(tid: int) -> str:
    try:
        with open(THREAD_NAME_FILE.format(tid=tid), encoding="utf-8") as named:
            return named.read().strip() or f"thread {tid}"
    except OSError:
        return f"thread {tid}"


def _thread_times() -> dict[int, float]:
    """CPU seconds used so far by each thread of this process."""
    try:
        return {int(t.id): float(t.user_time + t.system_time) for t in _SELF.threads()}
    except psutil.Error:
        return {}


def _core_loads() -> list[float]:
    return [float(load) for load in psutil.cpu_percent(percpu=True)]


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
        threads: Callable[[], dict[int, float]] = _thread_times,
        cores: Callable[[], list[float]] = _core_loads,
        name: Callable[[int], str] = _thread_name,
    ) -> None:
        self._lag: LoopLag = lag
        self._clock: Callable[[], float] = clock
        self._cpu: Callable[[], float] = cpu
        self._at: float = clock()
        self._used: float = cpu()
        self._threads: Callable[[], dict[int, float]] = threads
        self._cores: Callable[[], list[float]] = cores
        self._name: Callable[[int], str] = name
        self._thread_used: dict[int, float] = threads()
        _ = cores()  # the first reading has nothing to compare with

    def _busiest(self, elapsed: float) -> list[ThreadOut]:
        now = self._threads()
        before, self._thread_used = self._thread_used, now
        if elapsed <= 0:
            return []
        shares = {
            tid: (used - before.get(tid, 0.0)) / elapsed * PERCENT
            for tid, used in now.items()
        }
        busy = sorted(
            (item for item in shares.items() if item[1] >= MIN_THREAD_PERCENT),
            key=lambda item: item[1],
            reverse=True,
        )
        return [
            ThreadOut(name=self._name(tid), cpu_percent=round(share, 1))
            for tid, share in busy[:BUSIEST_THREADS]
        ]

    def read(self) -> ProcessOut:
        now, used = self._clock(), self._cpu()
        elapsed = now - self._at
        share = (used - self._used) / elapsed * PERCENT if elapsed > 0 else 0.0
        self._at, self._used = now, used
        return ProcessOut(
            cpu_percent=round(share, 1),
            cores=[round(load, 1) for load in self._cores()],
            busiest_threads=self._busiest(elapsed),
            memory_mb=_resident_megabytes(),
            threads=threading.active_count(),
            loop_lag_ms=round(self._lag.take_worst_ms(), 1),
        )
