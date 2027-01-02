"""Choosing which decoded pictures to keep, by their timestamps, for a lower rate."""

from typing import final

from strawberry_remote.core.media.source.constants import (
    CADENCE_RESET_SECONDS,
    CADENCE_SLACK,
)


@final
class Cadence:
    """Keeps pictures at no more than `rate` a second: 60 to 30 keeps every other
    one, and 50 to 30 keeps three in five, where a whole step would keep 25."""

    def __init__(self, rate: float) -> None:
        self._interval: float = 1.0 / rate
        self._due: float | None = None

    def keep(self, seconds: float | None) -> bool:
        """Whether the picture shown at `seconds` is kept (one with no time is)."""
        if seconds is None:
            return True
        due = self._due
        if due is not None and abs(seconds - due) <= CADENCE_RESET_SECONDS:
            if seconds < due - self._interval * CADENCE_SLACK:
                return False
            base = due if seconds < due + self._interval else seconds
        else:
            base = seconds
        self._due = base + self._interval
        return True
