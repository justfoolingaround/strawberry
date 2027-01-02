"""The open stream, which outlives the items played on it."""

import asyncio
from collections.abc import Callable
from contextlib import AsyncExitStack
from dataclasses import dataclass
from typing import Annotated, final

from strawberry_remote.common.asyncx.quietly import quietly
from strawberry_remote.common.logs import get_logger
from strawberry_remote.core.media.source import VideoPlan
from strawberry_remote.core.media.source.slate import SlateSource
from strawberry_remote.diagnostics import DeviceProfile
from strawberry_remote.engine import AnyPlayback, AnyVoice
from strawberry_remote.models import Settings
from strawberry_remote.player.constants import CLOSE_SECONDS
from strawberry_remote.quality.plan import stage_key, stream_plan
from strawberry_remote.screens.slate_art import Message, SlateArt
from strawberry_remote.settings.schema import Wire

logger = get_logger("webui.controller")


@dataclass(eq=False)
class Stage:
    """The open stream: it outlives the items played on it."""

    stack: AsyncExitStack
    playback: AnyPlayback
    slate: SlateSource
    art: SlateArt
    plan: VideoPlan
    key: Annotated[
        tuple[object, ...],
        "the settings it was opened with; a change to any of them reopens it",
    ]


Floor = tuple[int, int, int]


class StageRefused(RuntimeError):
    """A stream was asked for while the settings say voice only."""


@final
class StageManager:
    """Opens, retunes in place, and closes the one stream."""

    def __init__(
        self,
        *,
        settings: Callable[[], Settings],
        floor: Callable[[], Floor | None],
        through: Callable[[], Floor | None],
        status_message: Callable[[], Message],
        retune_message: Callable[[VideoPlan], Message],
        changed: Callable[[], None],
        closing: Callable[[], None],
        wire: Wire,
        device: DeviceProfile,
    ) -> None:
        self._wire = wire
        self._device = device
        self._settings = settings
        self._floor = floor
        self._through = through
        self._status_message = status_message
        self._retune_message = retune_message
        self._changed = changed
        self._closing = closing
        self.stage: Stage | None = None
        self._lock = asyncio.Lock()

    async def ensure(self, voice: AnyVoice) -> Stage:
        """The stream, opened if it is not (or is not what the settings say)."""
        if self._settings().mode == "audio":
            raise StageRefused("voice only: nothing is streamed")
        async with self._lock:
            stage = self.stage
            if stage is not None and stage.key != stage_key(self._settings()):
                await self._close_locked()
                stage = None
            if stage is not None:
                await self._retune_locked(stage)
                return stage
            stage = await self._open(voice)
            self.stage = stage
        self._changed()
        return stage

    async def close(self) -> None:
        async with self._lock:
            await self._close_locked()

    async def _open(self, voice: AnyVoice) -> Stage:
        settings = self._settings()
        plan = self._plan(settings)
        art = SlateArt()
        art.show(self._status_message())
        slate = SlateSource(
            art.draw, plan, accel=self._device.acceleration(settings.hardware)
        )
        stack = AsyncExitStack()
        try:
            opened = (
                voice.open_camera(
                    slate,
                    codec=settings.codec,
                    rtx=self._wire.rtx,
                    repeat=False,
                    audio=True,
                    plan=plan,
                )
                if settings.mode == "camera"
                else voice.open_go_live(
                    slate,
                    codec=settings.codec,
                    rtx=self._wire.rtx,
                    video_extension=self._wire.video_extension,
                    repeat=False,
                    audio=True,
                    plan=plan,
                    profile=settings.profile if settings.mode == "go_live" else None,
                )
            )
            playback = await stack.enter_async_context(opened)
        except BaseException:
            await quietly(stack.aclose())
            raise
        return Stage(stack, playback, slate, art, plan, stage_key(settings))

    async def _retune_locked(self, stage: Stage) -> None:
        """Change an open stream's size and rate in place, if they need it."""
        settings = self._settings()
        plan = self._plan(settings)
        retune = stage.playback.retune
        if plan == stage.plan or retune is None:
            return
        logger.info(
            "the stream changes to {}x{}@{} in place",
            plan.width,
            plan.height,
            plan.fps,
        )
        stage.art.show(self._retune_message(plan))
        await retune(plan)
        slate = SlateSource(
            stage.art.draw, plan, accel=self._device.acceleration(settings.hardware)
        )
        assert stage.playback.codec is not None
        _ = slate.configure(stage.playback.codec, profile=settings.profile, plan=plan)
        stage.playback.play_source(slate)
        stage.slate, stage.plan = slate, plan
        self._changed()

    def _plan(self, settings: Settings) -> VideoPlan:
        """The stream's size and rate: the settings, within what the device makes."""
        caps = self._device.recommendation(settings.hardware)
        return stream_plan(settings, self._floor(), caps, self._through())

    async def _close_locked(self) -> None:
        stage, self.stage = self.stage, None
        self._closing()
        if stage is not None:
            await quietly(asyncio.wait_for(stage.stack.aclose(), CLOSE_SECONDS))
