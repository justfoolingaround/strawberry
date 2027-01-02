"""The device survey as the application uses it: run once, kept, applied."""

import asyncio
import itertools
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Literal, final

from strawberry_cord import (
    SOFTWARE,
    Bitrate,
    Cord,
    ProbeResult,
    Recommendation,
    Survey,
)

from strawberry_remote.common.logs import get_logger
from strawberry_remote.common.models import Frozen
from strawberry_remote.diagnostics.constants import H264_FAMILY
from strawberry_remote.diagnostics.store import DeviceStore
from strawberry_remote.ext.api import SourcePreference
from strawberry_remote.quality.constants import FRAME_RATES, RESOLUTIONS
from strawberry_remote.quality.plan import point_bitrate

logger = get_logger("diagnostics")

type DiagnosticsState = Literal["idle", "running", "done", "failed", "cancelled"]
type Surveyor = Callable[[Callable[[ProbeResult], None]], Awaitable[Survey]]
"""Surveys this machine, telling of each probe; cancelled, it stops after one."""


def surveyor(cord: Cord) -> Surveyor:
    """The player's survey, at the bitrates streams are really sent at."""
    sizes = [(width, height) for width, height, _ in RESOLUTIONS.values()]
    rates = [rate for rate in FRAME_RATES if isinstance(rate, int)]
    bitrates = [
        Bitrate(
            width=width,
            height=height,
            fps=fps,
            bitrate=point_bitrate(width, height, fps),
        )
        for (width, height), fps in itertools.product(sizes, rates)
    ]

    async def run(progress: Callable[[ProbeResult], None]) -> Survey:
        return await cord.survey(progress, bitrates=bitrates)

    return run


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


async def survey_now(
    store: DeviceStore, survey: Surveyor, progress: Callable[[ProbeResult], None]
) -> Survey:
    """Survey this machine and keep the result."""
    made = await survey(progress)
    store.save(made)
    return made


@final
class DeviceProfile:
    """This machine's survey: which hardware to use, and what it keeps up with."""

    def __init__(self, store: DeviceStore, survey: Surveyor) -> None:
        self._store: DeviceStore = store
        self._surveyor: Surveyor = survey
        self._survey: Survey | None = store.load()
        self._state: DiagnosticsState = "done" if self._survey else "idle"
        self._results: list[ProbeResult] = []
        self._error: str | None = None
        self._stopping: bool = False
        self._work: asyncio.Future[Survey] | None = None
        self._run: int = 0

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

    def preference(self, hardware: str) -> SourcePreference:
        """The renditions worth fetching: what the device keeps up with."""
        advice = self.recommendation(hardware)
        if advice is None:
            return SourcePreference()
        points = tuple((q.point.height, q.point.fps) for q in advice.qualified)
        hardware_decodes = advice.decoder_for(H264_FAMILY) != SOFTWARE
        codecs = advice.prefer_codecs if hardware_decodes else ()
        return SourcePreference(points=points, codecs=codecs)

    def status(self) -> DiagnosticsStatus:
        return DiagnosticsStatus(
            state=self._state,
            results=tuple(self._results),
            survey=self._survey,
            error=self._error,
            run=self._run,
            stopping=self.running and self._stopping,
            can_start=not self.running,
            blocked="a survey is already running" if self.running else "",
        )

    def cancel(self) -> bool:
        """Stop a running survey after the probe in hand; False when none runs."""
        if not self.running:
            return False
        if not self._stopping:
            self._stopping = True
            if self._work is not None:
                _ = self._work.cancel()
        return True

    def begin(self) -> bool:
        """Claim the one survey slot; False when a survey already runs."""
        if self.running:
            return False
        self._state, self._results, self._error = "running", [], None
        self._stopping = False
        self._run += 1
        return True

    async def run(self, changed: Callable[[], None]) -> None:
        """Run the claimed survey and keep it; `changed` after each probe."""

        def progress(result: ProbeResult) -> None:
            self._results.append(result)
            changed()

        self._work = asyncio.ensure_future(self._surveyor(progress))
        if self._stopping:
            _ = self._work.cancel()
        try:
            _ = await asyncio.wait({self._work})
        except asyncio.CancelledError:
            _ = self.cancel()
            raise
        finally:
            work, self._work = self._work, None
            if work.done():
                self._conclude(work)

    def _conclude(self, work: "asyncio.Future[Survey]") -> None:
        if work.cancelled() or self._stopping:
            # one asked to stop during the last probe is not kept either
            self._finish("cancelled", None, None)
            logger.info("the device survey was cancelled")
            return
        failure = work.exception()
        if failure is not None:
            logger.opt(exception=failure).error("the device survey failed")
            self._finish("failed", None, f"{type(failure).__name__}: {failure}")
            return
        made = work.result()
        try:
            self._store.save(made)
        except OSError as exc:
            logger.warning("the device survey could not be saved ({})", exc)
        self._finish("done", made, None)
        logger.info("device survey done: {}", "; ".join(made.recommendation.rationale))

    def _finish(
        self, state: DiagnosticsState, made: Survey | None, error: str | None
    ) -> None:
        self._state, self._error = state, error
        if made is not None:
            self._survey = made
