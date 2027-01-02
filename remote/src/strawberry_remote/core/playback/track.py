"""One stream's send loop: take timed payloads from a source, release each at
the moment the shared timeline says it is due.

This replaces "sleep one interval after each frame". A frame is sent when its
*presentation time* arrives on the clock every track shares, so a track that
was late, a source that hiccuped or a variable frame rate cannot move audio and
video relative to each other: where a frame belongs is a property of the
frame, not of how many came before it.
"""

import enum
import threading
import time
from collections.abc import Iterator
from typing import Annotated, Protocol, cast

from strawberry_remote.common.logs import Log, context_thread, get_logger
from strawberry_remote.core.media.frames import Timed
from strawberry_remote.core.media.source.cancel import ReadCancelled, give_up_when
from strawberry_remote.core.playback.clock.constants import (
    LAG_GIVE_UP_SECONDS,
    RESTART_DELAY,
)
from strawberry_remote.core.playback.clock.controls import PlaybackControls
from strawberry_remote.core.playback.clock.lag import LagReport, RestartTally
from strawberry_remote.core.playback.clock.timeline import (
    GateRestarted,
    MediaGate,
    Timeline,
)
from strawberry_remote.core.playback.constants import (
    GIVE_UP_FAILURES,
    MIN_SLEEP,
    RECOVERED_SECONDS,
    STREAMER,
    WATCHED_SLEEP_SECONDS,
)
from strawberry_remote.core.playback.sinks import MediaSink
from strawberry_remote.core.playback.switch import SourceSwitch


class _TimedReader[P](Protocol):
    def iter_timed(self) -> Iterator[Timed[P]]: ...


class _Outcome(enum.Enum):
    STOP = enum.auto()
    RESTART = enum.auto()
    FINISHED = enum.auto()
    RETRY = enum.auto()


class _Stopped(Exception):
    """The playback was stopped while a track was running."""


class _Restart(Exception):
    """The source was repositioned (a seek): reopen it, now."""


class Track[P]:
    """Sends one stream (`media`) of `source` through `sink`, until stopped."""

    def __init__(
        self,
        source: SourceSwitch,
        sink: MediaSink[P],
        timeline: Timeline,
        controls: PlaybackControls,
        *,
        interval: float,
        gate: MediaGate | None = None,
    ) -> None:
        self.source: SourceSwitch = source
        self.sink: MediaSink[P] = sink
        self.timeline: Timeline = timeline
        self.controls: PlaybackControls = controls
        self.interval: Annotated[
            float, "frame spacing, used only for a source that carries no timestamps"
        ] = interval
        self.gate: MediaGate | None = gate
        self.media: str = sink.media
        self.log: Log = get_logger(f"{STREAMER}.{self.media}")

    def spawn(self) -> threading.Thread:
        thread = context_thread(self.run, name=f"send-{self.media}")
        thread.start()
        return thread

    def run(self) -> None:
        restarts = RestartTally(self.log, self.media)
        last_epoch = self.controls.epoch
        while not self.controls.stopped:
            epoch = self.controls.epoch
            if epoch != last_epoch:
                # Another item or position: failures of the last one do not count.
                restarts, last_epoch = RestartTally(self.log, self.media), epoch
            try:
                current, opened = self.source.reader(self.media)
            except Exception:
                restarts.record("could not open the source", exc_info=True)
                if self._give_up(restarts, epoch):
                    if not self.controls.idle_until_restart(epoch):
                        return
                    restarts = RestartTally(self.log, self.media)
                    continue
                time.sleep(RESTART_DELAY)
                continue
            reader = cast("_TimedReader[P]", opened)

            outcome = self._play_once(current, reader, restarts, epoch)
            if outcome is _Outcome.STOP:
                return
            if outcome is _Outcome.RESTART:
                continue
            if outcome is _Outcome.FINISHED:
                if not self.controls.idle_until_restart(epoch):
                    return
                continue
            if self.controls.stopped:
                return
            if self._give_up(restarts, epoch):
                if not self.controls.idle_until_restart(epoch):
                    return
                restarts = RestartTally(self.log, self.media)
                continue
            time.sleep(RESTART_DELAY)

    def _give_up(self, restarts: RestartTally, epoch: int) -> bool:
        """Whether to stop retrying: a source that does not repeat failing
        `GIVE_UP_FAILURES` times in a row ends the track as failed."""
        if self.controls.repeat or restarts.count < GIVE_UP_FAILURES:
            return False
        if not restarts.errors:
            # Only ever a clean end, reopened to nothing: a live broadcast is over.
            counted = self.controls.track_finished(epoch)
            if not counted and self.controls.epoch != epoch:
                return False
            self.log.info(
                "{}: the source ended ({} reopenings)", self.media, restarts.count
            )
            return True
        why = f"the source failed {restarts.count} times in a row"
        counted = self.controls.track_failed(why, epoch)
        if not counted and self.controls.epoch != epoch:
            return False  # repositioned meanwhile: the next try is a new one
        self.log.error("{}: giving up: {}", self.media, why)
        return True

    def _play_once(
        self,
        current: object,
        reader: _TimedReader[P],
        restarts: RestartTally,
        epoch: int,
    ) -> _Outcome:
        """Send everything `reader` has, then say how that went."""
        delivered = [0]
        since = time.perf_counter()
        controls = self.controls
        try:
            with give_up_when(lambda: controls.stopped or controls.epoch != epoch):
                self._run_once(reader, restarts, delivered, epoch)
            if self.controls.epoch != epoch:
                return _Outcome.RESTART
            if not self.controls.repeat and self.source.seekable:
                counted = self.controls.track_finished(epoch)
                if not counted and self.controls.epoch != epoch:
                    return _Outcome.RESTART  # repositioned as it ended
                self.log.info("{} ended after {} frames", self.media, delivered[0])
                return _Outcome.FINISHED
            restarts.record(
                f"source ended after {delivered[0]} frames "
                + f"({time.perf_counter() - since:.0f}s)",
                failed=False,
            )
        except _Stopped:
            self.log.debug("{} stopped after {} frames", self.media, delivered[0])
            return _Outcome.STOP
        except ReadCancelled:
            self.log.debug("{} let go of a wait for the source", self.media)
            return _Outcome.STOP if self.controls.stopped else _Outcome.RESTART
        except _Restart:
            self.log.debug(
                "{} reopening the source after {} frames (repositioned)",
                self.media,
                delivered[0],
            )
            return _Outcome.RESTART
        except Exception:
            if self.controls.epoch != epoch:
                return _Outcome.RESTART
            restarts.record(
                f"source failed after {delivered[0]} frames "
                + f"({time.perf_counter() - since:.0f}s)",
                exc_info=True,
            )
        finally:
            self.source.release(current)
        return _Outcome.RETRY

    def _run_once(
        self,
        reader: _TimedReader[P],
        restarts: RestartTally,
        delivered: list[int],
        epoch: int,
    ) -> None:
        lag = LagReport(self.log, self.media)
        first_rel = 0.0
        for item in reader.iter_timed():
            self._raise_if_stopped()
            self._raise_if_stale(epoch)
            if delivered[0] == 0:
                self._begin(item, epoch)
            if not self.controls.wait_while_paused(epoch):
                raise _Stopped
            self._raise_if_stale(epoch)

            rel = self._relative(item, delivered[0])
            if delivered[0] == 0:
                first_rel = rel
            self._sleep_until_due(rel, lag, epoch)
            while self.controls.paused:  # paused during the last sleep: hold it too
                if not self.controls.wait_while_paused(epoch):
                    raise _Stopped
                self._raise_if_stale(epoch)
                self._sleep_until_due(rel, lag, epoch)
            self._raise_if_stopped()
            self._raise_if_stale(epoch)

            self.sink.send(item.payload, rel)
            delivered[0] += 1
            self._note_progress(delivered[0], restarts, rel - first_rel, item.pts)

    def _raise_if_stopped(self) -> None:
        if self.controls.stopped:
            raise _Stopped

    def _raise_if_stale(self, epoch: int) -> None:
        if self.controls.epoch != epoch:
            raise _Restart

    def _sleep_until_due(self, rel: float, lag: LagReport, epoch: int) -> None:
        timeline = self.timeline
        generation = timeline.generation
        delay = timeline.due(timeline.run_start + rel) - time.perf_counter()
        lag.note(delay)
        if delay < -LAG_GIVE_UP_SECONDS:
            if timeline.slip(-delay, generation):
                self.log.info(
                    "{} dropped {:.0f} ms of backlog and rejoined the clock",
                    self.media,
                    -delay * 1000,
                )
            delay = 0.0
        while delay > WATCHED_SLEEP_SECONDS:
            time.sleep(WATCHED_SLEEP_SECONDS)
            self._raise_if_stopped()
            self._raise_if_stale(epoch)
            if not self.controls.wait_while_paused(epoch):
                raise _Stopped
            self._raise_if_stale(epoch)
            delay = timeline.due(timeline.run_start + rel) - time.perf_counter()
        time.sleep(max(delay, MIN_SLEEP))

    def _note_progress(
        self, delivered: int, restarts: RestartTally, played: float, at: float | None
    ) -> None:
        """`played`: seconds of media sent in this run; `at`: where in the media."""
        if delivered == 1:
            self.log.info("first frame from {}", type(self.source).__name__)
        elif delivered == 2:
            self.log.info("sent first packet to the wire")
        if restarts.passed(at) and played >= RECOVERED_SECONDS:
            restarts.ok()

    def _begin(self, first: Timed[P], epoch: int) -> None:
        """First frame in hand: wait for the other track, then start the run."""
        if first.pts is not None:
            pts = first.pts
            if self.gate is None:
                self.timeline.offer(pts)
            else:
                try:
                    self.gate.admit(epoch, lambda: self.timeline.offer(pts))
                except GateRestarted:
                    raise _Restart from None
        if self.gate is not None:
            try:
                self.gate.wait(self.media, epoch)
            except GateRestarted:
                raise _Restart from None
        else:
            _ = self.timeline.begin_run()
        self.sink.begin_run(self.timeline.run_start)

    def _relative(self, item: Timed[P], delivered: int) -> float:
        """Seconds into the run. Counted, for a source without timestamps."""
        if item.pts is None:
            return delivered * self.interval
        return max(0.0, item.pts - self.timeline.run_base)
