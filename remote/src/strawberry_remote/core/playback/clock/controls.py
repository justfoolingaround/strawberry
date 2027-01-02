"""Pause, resume and stop for one playback, from any thread.

The same surface as discord.py's `AudioPlayer` (`pause`, `resume`, `stop`,
`is_playing`, `is_paused`), kept in one object shared by every track of a
playback so that they act together: pausing one stream and not the other would
put them out of step.
"""

import threading
from collections.abc import Callable
from typing import Annotated, final

from strawberry_remote.core.playback.clock.constants import EXTERNAL_EVENT_POLL_SECONDS
from strawberry_remote.core.playback.clock.timeline import Timeline


@final
class PlaybackControls:
    """What a playback is being asked to do."""

    def __init__(
        self,
        timeline: Timeline,
        external_pause: threading.Event | None = None,
        stop_event: threading.Event | None = None,
    ) -> None:
        self._timeline: Timeline = timeline
        self._external: threading.Event | None = external_pause
        self._resumed: threading.Event = threading.Event()
        self._resumed.set()
        self._changed: Annotated[
            threading.Condition,
            "notified by pause, resume, restart and stop; the waiters' wake-up",
        ] = threading.Condition()
        self._stopped: Annotated[
            threading.Event, "a caller-owned event may stand in for the playback's own"
        ] = stop_event if stop_event is not None else threading.Event()
        self._epoch: int = 0
        self.repeat: Annotated[
            bool,
            "whether a source that ends starts over",
        ] = True
        self._lock: threading.Lock = threading.Lock()
        self._running: int = 0
        self._expected: int = 0
        self._finished: threading.Event = threading.Event()
        self._failure: str | None = None
        self._on_finished: list[Callable[[], None]] = []
        self._on_restart: list[Callable[[int], None]] = []
        self._on_stop: list[Callable[[], None]] = []

    def _wake_waiters(self) -> None:
        with self._changed:
            self._changed.notify_all()

    def pause(self) -> None:
        self._resumed.clear()
        self._timeline.hold()
        self._wake_waiters()

    def resume(self) -> None:
        self._resumed.set()
        if not self._external_paused():
            self._timeline.release()
        self._wake_waiters()

    @property
    def epoch(self) -> int:
        """Changes whenever tracks must reopen their source (a seek)."""
        return self._epoch

    def restart(self) -> None:
        """Ask every track to drop its reader and open a fresh one."""
        with self._lock:
            self._epoch += 1
            self._running = self._expected
            self._finished.clear()
            self._failure = None
            epoch = self._epoch
        self._wake_waiters()
        for callback in list(self._on_restart):
            callback(epoch)

    def on_restart(self, callback: Callable[[int], None]) -> None:
        """Call `callback(epoch)` whenever the tracks are asked to reopen."""
        self._on_restart.append(callback)

    def forget_finish_callbacks(self) -> None:
        """Drop what was waiting on the source that is being replaced."""
        with self._lock:
            self._on_finished.clear()

    @property
    def running(self) -> int:
        """Tracks that have not yet played their source to the end."""
        return self._running

    def idle_until_restart(self, epoch: int) -> bool:
        """Wait, with the source ended, to be given another. False on stop."""
        with self._changed:
            while not self._stopped.is_set():
                if self._epoch != epoch:
                    return True
                _ = self._changed.wait(EXTERNAL_EVENT_POLL_SECONDS)
        return False

    def expect_tracks(self, count: int) -> None:
        """How many tracks must end before the playback has finished."""
        with self._lock:
            self._running = self._expected = count

    def track_finished(self, epoch: int) -> bool:
        """A track played its source of `epoch` to the end (and is not repeating).
        False, counting nothing, if the tracks were restarted since."""
        return self._end(epoch, None)

    def track_failed(self, why: str, epoch: int) -> bool:
        """A track gave up on its source: the whole playback ends now, saying why
        (the other track is not waited for). False if restarted since."""
        return self._end(epoch, why)

    def _end(self, epoch: int, failure: str | None) -> bool:
        """Count a track out, under one lock with the epoch check and the event, so
        neither a restart nor a `when_finished` in between is missed."""
        with self._lock:
            if epoch != self._epoch or self._finished.is_set():
                return False
            if failure is not None:
                self._failure = self._failure or failure
                self._running = 0
            else:
                self._running -= 1
            if self._running > 0:
                return True
            self._finished.set()
            callbacks = list(self._on_finished)
        for callback in callbacks:
            callback()
        return True

    @property
    def failure(self) -> str | None:
        """Why a track gave up on the source, if one did."""
        return self._failure

    @property
    def finished(self) -> bool:
        return self._finished.is_set()

    def when_finished(self, callback: Callable[[], None]) -> None:
        """Call `callback` (from a sender thread) once every track has ended;
        immediately if that has already happened."""
        with self._lock:
            if not self._finished.is_set():
                self._on_finished.append(callback)
                return
        callback()

    def stop(self) -> None:
        """End the playback. Wakes anything waiting on a pause."""
        self._stopped.set()
        self._resumed.set()
        self._wake_waiters()
        for callback in list(self._on_stop):
            callback()

    def on_stop(self, callback: Callable[[], None]) -> None:
        """Call `callback` when the playback is stopped (to wake other waits)."""
        self._on_stop.append(callback)

    @property
    def stopped(self) -> bool:
        return self._stopped.is_set()

    @property
    def paused(self) -> bool:
        return not self._stopped.is_set() and (
            not self._resumed.is_set() or self._external_paused()
        )

    def is_playing(self) -> bool:
        return not self._stopped.is_set() and not self.paused

    def is_paused(self) -> bool:
        return self.paused

    def wait_while_paused(self, epoch: int | None = None) -> bool:
        """Block through a pause; False if the playback was stopped meanwhile."""
        if not self.paused:
            return not self._stopped.is_set()
        self._timeline.hold()
        with self._changed:
            while self.paused:
                if epoch is not None and epoch != self._epoch:
                    return True
                _ = self._changed.wait(EXTERNAL_EVENT_POLL_SECONDS)
        if self._stopped.is_set():
            return False
        self._timeline.release()
        return True

    def _external_paused(self) -> bool:
        return self._external is not None and self._external.is_set()
