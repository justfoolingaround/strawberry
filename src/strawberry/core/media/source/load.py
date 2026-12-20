"""Keeping up with a live source: when the encoder is too slow, skip frames evenly."""

from typing import final

from strawberry.core.media.source.constants import (
    LOAD_GAIN,
    LOAD_HIGH,
    LOAD_LOW,
    LOAD_MAX_SKIPPED,
    LOAD_TARGET,
    LOAD_WINDOW_SECONDS,
)


@final
class EncodeLoad:
    """Measures how much of real time decoding and encoding take, and decides which
    frames to leave out so an encoder slower than the source still runs evenly.

    A live source cannot be waited for; an encoder that is too slow otherwise falls
    behind until the sender drops a whole backlog at once, which is the stutter."""

    def __init__(self) -> None:
        self._busy: float = 0.0
        self._lasted: float = 0.0
        self._owed: float = 0.0
        self.fraction: float = 0.0
        self.load: float = 0.0

    def record(self, busy: float, lasts: float) -> bool:
        """Work that took `busy` seconds on `lasts` seconds of source. True when the
        share of frames skipped has just changed."""
        self._busy += busy
        self._lasted += lasts
        if self._lasted < LOAD_WINDOW_SECONDS:
            return False
        self.load = self._busy / self._lasted
        self._busy = self._lasted = 0.0
        before = self.fraction
        if self.load > LOAD_HIGH or self.load < LOAD_LOW:
            adjusted = self.fraction + (self.load - LOAD_TARGET) * LOAD_GAIN
            self.fraction = min(LOAD_MAX_SKIPPED, max(0.0, adjusted))
        return (before == 0.0) != (self.fraction == 0.0)

    def skip(self) -> bool:
        """Whether to leave out the next frame; skipped ones are evenly spread."""
        self._owed += self.fraction
        if self._owed >= 1.0:
            self._owed -= 1.0
            return True
        return False
