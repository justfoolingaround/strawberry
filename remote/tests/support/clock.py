"""Run media time faster than the wall clock, for tests that wait on playback.

Only the modules that decide *when* a frame is due read time through this: the
timeline, the track loop, the real-time pacer and the lag meters. Scaling them
together keeps every ratio between them, so a 3 s wait for position takes 3/scale
real seconds and nothing else about playback changes.
"""

from __future__ import annotations

import time as real_time
from types import ModuleType

SCALED_MODULES = (
    "strawberry_remote.core.playback.clock.timeline",
    "strawberry_remote.core.playback.clock.lag",
    "strawberry_remote.core.playback.track",
    "strawberry_remote.core.playback.session",
    "strawberry_remote.core.media.pace.realtime",
)


class ScaledTime:
    """The `time` module with `scale` seconds passing for every real one."""

    def __init__(self, scale: float) -> None:
        self.scale: float = scale

    def perf_counter(self) -> float:
        return real_time.perf_counter() * self.scale

    def monotonic(self) -> float:
        return real_time.monotonic() * self.scale

    def sleep(self, seconds: float) -> None:
        real_time.sleep(seconds / self.scale)

    def __getattr__(self, name: str) -> object:
        return getattr(real_time, name)


def scaled(modules: tuple[str, ...], scale: float) -> dict[ModuleType, ScaledTime]:
    import importlib

    shim = ScaledTime(scale)
    return {importlib.import_module(name): shim for name in modules}


class Clock:
    """A callable clock a test moves by hand: set `now` to pass time."""

    def __init__(self, now: float = 100.0) -> None:
        self.now: float = now

    def __call__(self) -> float:
        return self.now
