"""The media clock the senders share, and the gate that starts them together."""

import threading
import time
from collections.abc import Callable
from typing import Annotated, final

from strawberry_remote.common.logs import get_logger

logger = get_logger("streamer")


@final
class Timeline:
    """The one media clock every sender of a connection runs on."""

    def __init__(self) -> None:
        self._lock: threading.Lock = threading.Lock()
        self._origin: float = time.perf_counter()
        self._held_since: float | None = None
        self._generation: int = 0
        self.run_start: Annotated[
            float, "timeline time at which the current run's own time zero sits"
        ] = 0.0
        self.run_base: Annotated[
            float, "the source timestamp that maps to `run_start`"
        ] = 0.0
        self.runs: Annotated[
            int,
            "runs begun so far",
        ] = 0
        self.started: bool = False
        self.slips: Annotated[
            int, "times a stalled sender dropped its backlog and rejoined"
        ] = 0
        self._offers: list[float] = []
        self._watchers: Annotated[
            list[Callable[[], None]], "told, from any thread, when `started` flips"
        ] = []

    @property
    def generation(self) -> int:
        return self._generation

    def now(self) -> float:
        """Timeline seconds. Frozen while paused."""
        held = self._held_since
        reference = held if held is not None else time.perf_counter()
        return reference - self._origin

    def due(self, timeline_seconds: float) -> float:
        """The `perf_counter` reading at which `timeline_seconds` is due."""
        return self._origin + timeline_seconds

    def expect(self, position: float) -> None:
        """Say where the media will be once the next run starts."""
        with self._lock:
            self.run_start = self.now()
            self.run_base = position
            self.started = False
        self._announce_start_change()

    def watch_started(self, callback: Callable[[], None]) -> Callable[[], None]:
        """Call `callback` whenever `started` flips; returns how to stop."""
        self._watchers.append(callback)

        def stop() -> None:
            if callback in self._watchers:
                self._watchers.remove(callback)

        return stop

    def _announce_start_change(self) -> None:
        for callback in list(self._watchers):
            callback()

    def position(self) -> float:
        """Seconds into the media the clock is at. Frozen while paused."""
        return self.run_base + max(0.0, self.now() - self.run_start)

    def offer(self, pts: float) -> None:
        """A stream's first timestamp of the coming run, before the gate."""
        with self._lock:
            self._offers.append(pts)

    def forget_offers(self) -> None:
        """Drop first timestamps offered for a run that is being replaced."""
        with self._lock:
            self._offers.clear()

    def begin_run(self) -> float:
        """Start a run of the source at the present; returns where it starts."""
        with self._lock:
            self.run_start = self.now()
            self.run_base = min(self._offers, default=0.0)
            self._offers.clear()
            self.runs += 1
            self.started = True
            start = self.run_start
        self._announce_start_change()
        return start

    def slip(self, seconds: float, generation: int) -> bool:
        """Push the schedule `seconds` later: rejoin the clock after a stall."""
        with self._lock:
            if generation != self._generation:
                return False
            self._origin += seconds
            self._generation += 1
            self.slips += 1
            return True

    def hold(self) -> None:
        """Stop the clock. Idempotent, so every sender can say so."""
        with self._lock:
            if self._held_since is None:
                self._held_since = time.perf_counter()

    def release(self) -> None:
        """Start the clock again, picking up where it stopped."""
        with self._lock:
            if self._held_since is not None:
                self._origin += time.perf_counter() - self._held_since
                self._held_since = None
                self._generation += 1


class GateRestarted(Exception):
    """The source a sender was waiting at the gate with has been replaced."""


@final
class MediaGate:
    """Holds every sender until all of them have produced a first frame."""

    TIMEOUT: Annotated[
        float,
        "How long a sender waits for its peers before starting alone",
    ] = 10.0

    def __init__(
        self,
        parties: int,
        timeout: float = TIMEOUT,
        on_release: Callable[[], object] | None = None,
    ) -> None:
        self.parties: int = parties

        def action() -> None:
            if on_release is not None:
                _ = on_release()

        self._barrier: threading.Barrier = threading.Barrier(parties, action=action)
        self._timeout: float = timeout
        self._on_release: Callable[[], object] | None = on_release
        self._epoch: Annotated[
            int, "which opening of the source the gate is waiting for"
        ] = 0
        self._lock: threading.Lock = threading.Lock()

    @property
    def epoch(self) -> int:
        return self._epoch

    def restart(self, epoch: int) -> None:
        """The source is being replaced."""
        with self._lock:
            self._epoch = epoch
        self._barrier.reset()

    def admit(self, epoch: int, action: Callable[[], object]) -> None:
        """Run `action` unless the source this frame came from was replaced."""
        with self._lock:
            if epoch != self._epoch:
                raise GateRestarted
            _ = action()

    def wait(self, label: str, epoch: int = 0) -> None:
        """Block until every sender has a first frame, or the timeout."""
        if epoch != self._epoch:
            raise GateRestarted
        if self.parties <= 1:
            if self._on_release is not None:
                _ = self._on_release()
            return
        try:
            _ = self._barrier.wait(self._timeout)
        except threading.BrokenBarrierError:
            if epoch != self._epoch:
                raise GateRestarted from None
            logger.warning(
                "{} started without the other {} sender(s) after {:.0f}s",
                label,
                self.parties - 1,
                self._timeout,
            )
            if self._on_release is not None:
                _ = self._on_release()
