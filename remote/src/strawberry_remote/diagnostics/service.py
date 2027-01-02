"""The device survey as the application uses it: run once, kept, applied."""

import asyncio
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Literal, final

from strawberry_remote.common.logs import get_logger
from strawberry_remote.common.models import Frozen
from strawberry_remote.core.media.accel import SOFTWARE, SOFTWARE_ONLY, Acceleration
from strawberry_remote.core.media.probe import (
    ProbeJob,
    ProbeResult,
    Recommendation,
    Survey,
    survey,
)
from strawberry_remote.core.media.probe.supervise import run_job
from strawberry_remote.diagnostics.constants import H264_FAMILY
from strawberry_remote.diagnostics.store import DeviceStore
from strawberry_remote.ext.api import SourcePreference
from strawberry_remote.quality.plan import measured_move, measured_pair, point_bitrate

logger = get_logger("diagnostics")

type DiagnosticsState = Literal["idle", "running", "done", "failed", "cancelled"]
type Surveyor = Callable[
    [Callable[[ProbeResult], None], Callable[[ProbeJob], ProbeResult]], Survey
]


class DiagnosticsStatus(Frozen):
    """Where a survey is, what it found so far, and the one in use."""

    state: DiagnosticsState
    results: tuple[ProbeResult, ...] = ()
    survey: Survey | None = None
    error: str | None = None
    run: int = 0
    stopping: bool = False
    can_start: bool = True
    blocked: str = ""


class Cancelled(Exception):
    """The survey was stopped between two probes."""


def _survey(
    progress: Callable[[ProbeResult], None], runner: Callable[[ProbeJob], ProbeResult]
) -> Survey:
    return survey(progress, runner, point_bitrate)


def survey_now(store: DeviceStore, progress: Callable[[ProbeResult], None]) -> Survey:
    """Survey this machine here and now (blocking), and keep the result."""
    made = survey(progress, bitrate=point_bitrate)
    store.save(made)
    return made


@final
class DeviceProfile:
    """This machine's survey: which hardware to use, and what it keeps up with."""

    def __init__(self, store: DeviceStore, surveyor: Surveyor = _survey) -> None:
        self._store: DeviceStore = store
        self._surveyor: Surveyor = surveyor
        self._survey: Survey | None = store.load()
        self._state: DiagnosticsState = "done" if self._survey else "idle"
        self._results: list[ProbeResult] = []
        self._error: str | None = None
        self._cancel: threading.Event = threading.Event()
        self._run: int = 0
        self._lock: threading.Lock = threading.Lock()

    @property
    def path(self) -> Path | None:
        return self._store.path

    @property
    def survey(self) -> Survey | None:
        return self._survey

    @property
    def running(self) -> bool:
        return self._state == "running"

    def recommendation(self, hardware: str) -> Recommendation | None:
        """The survey's advice, unless hardware is switched off."""
        if hardware == "off" or self._survey is None:
            return None
        return self._survey.recommendation

    def acceleration(self, hardware: str) -> Acceleration:
        advice = self.recommendation(hardware)
        return SOFTWARE_ONLY if advice is None else advice.acceleration()

    def acceleration_for(
        self,
        hardware: str,
        native: tuple[int, int, float] | None,
        size: tuple[int, int, int],
    ) -> Acceleration:
        """What to decode and encode an item of `native` size on, sent as `size`:
        what the survey measured for that move, if it measured one."""
        advice = self.recommendation(hardware)
        if advice is None:
            return SOFTWARE_ONLY
        move = None if native is None else measured_move(advice, native, size)
        if move is not None:
            decoder, encoder = move.decoder, move.encoder
        else:
            pair = measured_pair(advice, native, size)
            if pair is None:
                return advice.acceleration()
            decoder, encoder = pair
        decoders = () if decoder == SOFTWARE else ((H264_FAMILY, decoder),)
        return Acceleration(encoder=encoder, decoders=decoders, scale=advice.scale)

    def preference(self, hardware: str) -> SourcePreference:
        """The renditions worth fetching: what the device keeps up with."""
        advice = self.recommendation(hardware)
        if advice is None:
            return SourcePreference()
        points = tuple((q.point.height, q.point.fps) for q in advice.qualified)
        hardware_decodes = advice.acceleration().decoder_for(H264_FAMILY) != SOFTWARE
        codecs = advice.prefer_codecs if hardware_decodes else ()
        return SourcePreference(points=points, codecs=codecs)

    def status(self) -> DiagnosticsStatus:
        with self._lock:
            return DiagnosticsStatus(
                state=self._state,
                results=tuple(self._results),
                survey=self._survey,
                error=self._error,
                run=self._run,
                stopping=self._state == "running" and self._cancel.is_set(),
                can_start=self._state != "running",
                blocked="a survey is already running"
                if self._state == "running"
                else "",
            )

    def cancel(self) -> bool:
        """Stop a running survey after the probe in hand; False when none runs."""
        if not self.running:
            return False
        self._cancel.set()
        return True

    def begin(self) -> bool:
        """Claim the one survey slot; False when a survey already runs."""
        with self._lock:
            if self._state == "running":
                return False
            self._state, self._results, self._error = "running", [], None
            self._cancel.clear()
            self._run += 1
            return True

    async def run(
        self, changed: Callable[[], None], finished: Callable[[], None]
    ) -> None:
        """Run the claimed survey off the event loop and keep it; `changed` after
        each probe, `finished` once at the end, both on the event loop."""
        loop = asyncio.get_running_loop()

        def progress(result: ProbeResult) -> None:
            with self._lock:
                self._results.append(result)
            _ = loop.call_soon_threadsafe(changed)

        def runner(job: ProbeJob) -> ProbeResult:
            if self._cancel.is_set():
                raise Cancelled
            return run_job(job)

        try:
            made = await asyncio.to_thread(self._surveyor, progress, runner)
            if self._cancel.is_set():
                raise Cancelled  # asked during the last probe: not kept either
        except Cancelled:
            self._finish("cancelled", None, None)
            logger.info("the device survey was cancelled")
        except Exception as exc:
            logger.exception("the device survey failed")
            self._finish("failed", None, f"{type(exc).__name__}: {exc}")
        else:
            try:
                self._store.save(made)
            except OSError as exc:
                logger.warning("the device survey could not be saved ({})", exc)
            self._finish("done", made, None)
            logger.info(
                "device survey done: {}", "; ".join(made.recommendation.rationale)
            )
        finished()

    def _finish(
        self, state: DiagnosticsState, made: Survey | None, error: str | None
    ) -> None:
        with self._lock:
            self._state, self._error = state, error
            if made is not None:
                self._survey = made
