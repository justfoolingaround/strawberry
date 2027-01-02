"""Reporting for a sender that is slipping or whose source keeps failing.

Both are the same kind of problem: something goes wrong repeatedly, and the
useful log line is the first occurrence and then a summary, not one per frame.
"""

import time
from typing import Annotated, final

from strawberry_remote.common.logs import Log
from strawberry_remote.core.playback.clock.constants import (
    LAG_GIVE_UP_SECONDS,
    LAG_RECOVERED_SECONDS,
    LAG_WARN_SECONDS,
    RESTART_DELAY,
)

assert LAG_RECOVERED_SECONDS < LAG_WARN_SECONDS < LAG_GIVE_UP_SECONDS, (
    "the thresholds must nest, or a warning either never fires or never stops"
)


@final
class RestartTally:
    """Logs source restarts, collapsing repeats."""

    VERBOSE_FAILURES: Annotated[
        int, "log the first N failures in full, then only every k-th"
    ] = 3
    SUMMARY_EVERY: int = 20

    def __init__(self, log: Log, media: str) -> None:
        self.log: Log = log
        self.media: str = media
        self.count: int = 0
        self.errors: Annotated[
            int, "of `count`, the ones that failed (the rest ended cleanly)"
        ] = 0
        self.since: float = time.monotonic()
        self.at: Annotated[float | None, "media time of the last frame sent"] = None
        self.reached: Annotated[
            float | None, "the furthest a failed run got: recovery must pass it"
        ] = None

    def record(
        self, reason: str, *, exc_info: bool = False, failed: bool = True
    ) -> None:
        self.count += 1
        self.errors += failed
        if self.at is not None:
            self.reached = max(self.reached or self.at, self.at)
        if self.count <= self.VERBOSE_FAILURES:
            self.log.opt(exception=exc_info).error(
                "{}: {} (attempt {}, retrying in {:.0f}s)",
                self.media,
                reason,
                self.count,
                RESTART_DELAY,
            )
            return
        if self.count % self.SUMMARY_EVERY:
            return
        self.log.error(
            "{}: still failing after {} attempts over {:.0f}s (last: {})",
            self.media,
            self.count,
            time.monotonic() - self.since,
            reason,
        )

    def passed(self, at: float | None) -> bool:
        """Whether a run sending media at `at` is past where the last ones failed:
        replaying up to the same broken place again is no recovery."""
        self.at = at
        return at is None or self.reached is None or at > self.reached

    def ok(self) -> None:
        """Reset the tally after the source has actually delivered."""
        if self.count:
            self.log.info(
                "{} source recovered after {} failures ({:.0f}s)",
                self.media,
                self.count,
                time.monotonic() - self.since,
            )
        self.count = self.errors = 0
        self.since = time.monotonic()


@final
class LagReport:
    """The "behind schedule" warning, once per episode."""

    def __init__(self, log: Log, media: str) -> None:
        self._log: Log = log
        self._media: str = media
        self._since: float | None = None
        self._worst: float = 0.0

    def note(self, delay: float) -> None:
        """One packet's schedule error: negative is behind."""
        if delay < 0 and -delay > LAG_WARN_SECONDS:
            if self._since is None:
                self._since = time.perf_counter()
                self._worst = -delay
                self._log.warning(
                    "{} is {:.0f} ms behind schedule; past {:.0f} ms the backlog is "
                    + "dropped and the stream rejoins the clock (logged once "
                    + "per episode)",
                    self._media,
                    -delay * 1000,
                    LAG_GIVE_UP_SECONDS * 1000,
                )
            elif -delay > self._worst:
                self._worst = -delay
        elif self._since is not None and -delay < LAG_RECOVERED_SECONDS:
            self._log.info(
                "{} back on schedule after {:.1f}s, worst {:.0f} ms behind",
                self._media,
                time.perf_counter() - self._since,
                self._worst * 1000,
            )
            self._since = None
