"""Turn cumulative counters into rates, no more than once a second."""

import time
from collections.abc import Callable
from typing import NamedTuple

from strawberry_remote.stats.constants import BITS_PER_BYTE, KILOBIT, MIN_SAMPLE_SECONDS
from strawberry_remote.stats.models import MediaOut


class Totals(NamedTuple):
    frames: int
    packets: int
    bytes: int


class RateMeter:
    """Frames, packets and bytes a second, between one reading and the next."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock: Callable[[], float] = clock
        self._last: tuple[float, Totals] | None = None
        self._rates: MediaOut | None = None

    def read(self, totals: Totals) -> MediaOut:
        now = self._clock()
        previous = self._last
        if previous is not None and totals.frames >= previous[1].frames:
            then, before = previous
            elapsed = now - then
            if elapsed >= MIN_SAMPLE_SECONDS:
                self._rates = self._between(before, totals, elapsed)
                self._last = (now, totals)
        else:
            self._last = (now, totals)
            self._rates = None
        rates = self._rates or MediaOut()
        return rates.model_copy(
            update={
                "frames": totals.frames,
                "packets": totals.packets,
                "bytes": totals.bytes,
            }
        )

    @staticmethod
    def _between(before: Totals, after: Totals, seconds: float) -> MediaOut:
        return MediaOut(
            fps=round((after.frames - before.frames) / seconds, 1),
            packets_per_second=round((after.packets - before.packets) / seconds, 1),
            kbps=round(
                (after.bytes - before.bytes) * BITS_PER_BYTE / seconds / KILOBIT, 1
            ),
        )

    def reset(self) -> None:
        self._last = None
        self._rates = None
