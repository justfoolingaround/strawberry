"""Run a review when something happens or when its next deadline arrives.

Nothing here wakes up on a fixed beat: a review says when it next needs to run
(the earliest moment anything could change), and an event nudges it sooner.
"""

import asyncio
from collections.abc import Callable
from typing import final

from strawberry_remote.common.logs import get_logger
from strawberry_remote.player.constants import (
    MIN_REVIEW_SECONDS,
    REVIEW_WATCHDOG_SECONDS,
)
from strawberry_remote.quality.constants import STARVED_AHEAD_SECONDS

logger = get_logger("schedule")


def starvation_delay(ahead: float | None) -> float | None:
    """Seconds until playing `ahead` seconds of buffer could leave it starved."""
    if ahead is None:
        return None
    return max(0.0, ahead - STARVED_AHEAD_SECONDS)


def milestone_delay(
    remaining: float | None,
    *,
    queued: bool,
    announced: bool,
    prefetch: float,
    up_next: float,
) -> float | None:
    """Seconds until the next thing to do near the end of the item: start
    opening the one after it, then tell the room what is next."""
    if remaining is None:
        return None
    waits: list[float] = []
    if queued and remaining > prefetch:
        waits.append(remaining - prefetch)
    if not announced and remaining > up_next:
        waits.append(remaining - up_next)
    return min(waits, default=None)


def earliest(*delays: float | None) -> float | None:
    due = [delay for delay in delays if delay is not None]
    return min(due) if due else None


@final
class Review:
    """Calls `review` soon after a nudge, and again when its returned delay runs out."""

    def __init__(
        self, loop: asyncio.AbstractEventLoop, review: Callable[[], float | None]
    ) -> None:
        self._loop: asyncio.AbstractEventLoop = loop
        self._review: Callable[[], float | None] = review
        self._timer: asyncio.TimerHandle | None = None
        self._queued: bool = False
        self._running: bool = False
        self._stopped: bool = False

    def nudge(self) -> None:
        """Something happened: review soon. Several nudges make one review."""
        if self._stopped or self._queued or self._running:
            return
        self._queued = True
        _ = self._loop.call_soon(self._run)

    def nudge_from_thread(self) -> None:
        try:
            _ = self._loop.call_soon_threadsafe(self.nudge)
        except RuntimeError as exc:
            logger.debug("no more reviews: the loop has closed ({})", exc)
            self._stopped = True

    def stop(self) -> None:
        self._stopped = True
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None

    def _run(self) -> None:
        self._queued = False
        if self._stopped:
            return
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
        self._running = True
        try:
            delay = self._review()
        except Exception:
            logger.exception("a progress review failed")
            delay = REVIEW_WATCHDOG_SECONDS
        finally:
            self._running = False
        if delay is None or self._stopped:
            return
        wait = min(max(delay, MIN_REVIEW_SECONDS), REVIEW_WATCHDOG_SECONDS)
        self._timer = self._loop.call_later(wait, self._run)
