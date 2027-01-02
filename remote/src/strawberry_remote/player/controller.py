"""The one player: a Discord session, a queue, and the commands on them."""

import asyncio
import contextlib
import secrets
import time
from collections.abc import AsyncGenerator, AsyncIterator, Callable, Coroutine
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from http import HTTPStatus
from typing import Annotated, final

from strawberry_remote.common.logs import (
    context,
    get_logger,
    hidden,
    playing,
    set_private,
)
from strawberry_remote.common.privacy import shareable
from strawberry_remote.core.facade import Strawberry
from strawberry_remote.core.media.accel import Acceleration
from strawberry_remote.core.media.codecs.specs import VIDEO_CODECS
from strawberry_remote.core.media.probe import Recommendation
from strawberry_remote.core.media.source import (
    ProbedVideo,
    Source,
    SourceUnavailable,
    VideoPlan,
)
from strawberry_remote.core.signaling.constants import (
    CLOSE_CODE_MEANINGS,
    FATAL_CLOSE_CODES,
)
from strawberry_remote.core.signaling.gateway import GatewayClosed
from strawberry_remote.diagnostics import DeviceProfile, DeviceStore, DiagnosticsStatus
from strawberry_remote.diagnostics.constants import H264_FAMILY
from strawberry_remote.engine import AnyPlayback, AnyVoice, Engine
from strawberry_remote.errors import CommandError
from strawberry_remote.events.broadcast import (
    Broadcaster,
    NoticeLevel,
    PushMessage,
    StateMessage,
)
from strawberry_remote.events.trail import StateTrail
from strawberry_remote.ext.registry import Extensions, load_extensions
from strawberry_remote.library.files import MediaFolder
from strawberry_remote.models import (
    BufferingOut,
    Channel,
    Directory,
    EnqueueManyRequest,
    EnqueueRequest,
    Item,
    ListingEntry,
    ListingOut,
    PlayedOut,
    Settings,
    SettingsUpdate,
    State,
    Status,
    SubtitleChoice,
)
from strawberry_remote.player.commands import async_command, command
from strawberry_remote.player.constants import (
    BUFFERING_REFRESH,
    CANCEL_SECONDS,
    DROPS_ALLOWED,
    DROPS_WINDOW_SECONDS,
    FAILED,
    FATAL_CLOSES_ALLOWED,
    GAVE_UP,
    MEDIA_LOST,
    PLAYING,
    REASONS,
    RECONNECT_BACKOFF,
    REOPEN_BACKOFF_SECONDS,
    RESUME_REWIND_SECONDS,
    STABLE_SESSION_SECONDS,
    TICK_SECONDS,
)
from strawberry_remote.player.prefetch import Prefetch
from strawberry_remote.player.schedule import (
    Review,
    earliest,
    milestone_delay,
    starvation_delay,
)
from strawberry_remote.player.stage import Stage, StageManager
from strawberry_remote.quality.buffering import Buffering, reading, starved
from strawberry_remote.quality.plan import (
    grow_floor,
    max_height,
    passthrough_point,
    settings_plan,
    stage_key,
)
from strawberry_remote.queue.autoplay import Autoplay
from strawberry_remote.queue.intake import Intake
from strawberry_remote.queue.playlist import Entry, Playlist
from strawberry_remote.resume.bookkeeping import Bookkeeping, PlayerSnapshot
from strawberry_remote.resume.ledger import Ledger
from strawberry_remote.resume.records import SavedChannel, SavedItem
from strawberry_remote.screens.artwork import Artwork, NowPlaying
from strawberry_remote.screens.preview_feed import preview_frames
from strawberry_remote.screens.slate_art import Kind, Message
from strawberry_remote.screens.status import (
    buffering_message,
    channel_label,
    status_message,
)
from strawberry_remote.session.channels import Channels
from strawberry_remote.settings.schema import Tuning, Wire
from strawberry_remote.stats.collect import StatsCollector
from strawberry_remote.stats.health import Health, HealthWatch
from strawberry_remote.stats.models import StatsOut
from strawberry_remote.subtitles import CurrentSubtitles, SubtitleUnavailable

logger = get_logger("webui.controller")


ClientFactory = Callable[[], AbstractAsyncContextManager[Strawberry]]


@dataclass(slots=True)
class _Progress:
    """What one playback's reviews remember between runs."""

    flowing: bool
    announced: bool = False
    starved_since: float | None = None
    waiting_since: float | None = None


@final
class Controller:
    def __init__(
        self,
        client_factory: ClientFactory,
        media: MediaFolder | None = None,
        *,
        clock: Callable[[], float] = time.time,
        ledger: Ledger | None = None,
        settings: Settings | None = None,
        tuning: Tuning | None = None,
        wire: Wire | None = None,
        extensions: Extensions | None = None,
        device: DeviceProfile | None = None,
    ) -> None:
        self.extensions: Extensions = (
            extensions if extensions is not None else load_extensions()
        )
        self.device: Annotated[
            DeviceProfile, "what this machine's survey found, and its advice"
        ] = device if device is not None else DeviceProfile(DeviceStore(None))
        self.tuning: Tuning = tuning if tuning is not None else Tuning()
        self._wire: Wire = wire if wire is not None else Wire(engine="python")
        self._engine: Engine = Engine(self._wire, self.device.path)
        self._factory = client_factory
        self._start_at: Annotated[
            dict[str, float],
            "who is in each voice channel READY described (missing",
        ] = {}
        self._start_paused: Annotated[
            set[str], "items to hold paused as they start: that is how they were left"
        ] = set()
        self._book = Bookkeeping(ledger, self._snapshot)
        if ledger is not None:
            self.extensions.keep_settings_in(ledger)
        self._entry_start = 0.0
        self.media: MediaFolder | None = media
        self._clock = clock
        self._address: str | None = None

        self.playlist = Playlist()
        self._intake = Intake(self.playlist, media, self.extensions)
        self._autoplay = Autoplay(self.extensions, self._intake)
        self._subtitles = CurrentSubtitles(
            lambda: self._publish(), self._redraw_buffered
        )
        self.settings = settings.model_copy() if settings is not None else Settings()
        self.extensions.adult = self.settings.adult != "off"
        # Incognito from the start too, not only once it is switched on.
        set_private(self.settings.incognito)
        self._book.incognito = self.settings.incognito
        self._client: Strawberry | None = None
        self._voice: AnyVoice | None = None
        self._channel: Channel | None = None
        self._voice_session: Annotated[
            str | None,
            "the gateway session the voice join belongs to",
        ] = None
        self._channels = Channels()

        self._stages = StageManager(
            settings=lambda: self.settings,
            floor=lambda: self._floor,
            through=lambda: self._through,
            status_message=lambda: self._slate_message(),
            retune_message=self._retune_message,
            changed=lambda: self._publish(),
            closing=lambda: self._ahead.drop(),
            wire=self._wire,
            device=self.device,
        )
        self._tasks: set[asyncio.Task[None]] = set()
        self._ahead = Prefetch(
            lambda: max_height(self.settings, self._caps()),
            self.extensions,
            lambda: self.device.acceleration(self.settings.hardware),
        )
        self.extensions.prefer(self.device.preference(self.settings.hardware))
        self._floor: Annotated[
            tuple[int, int, int] | None,
            "what 'auto' resolution has grown to; reset on leaving or a new choice",
        ] = None
        self._through: Annotated[
            tuple[int, int, int] | None,
            "the stream's size for the item being sent as it is, with no re-encode",
        ] = None
        self._slate_kind: Annotated[
            Kind, "what the status screen is saying, when it is what is being sent"
        ] = "idle"
        self._slate_detail: str = ""
        self._playback: AnyPlayback | None = None
        self._last_position: float = 0.0
        self._last_seekable: Annotated[
            bool, "the item last played on the stream could be repositioned"
        ] = True
        self._current: Item | None = None
        self._stops: Annotated[
            int, "how often playback was stopped: a lookup from before one is stale"
        ] = 0
        self._entry: Annotated[
            Entry | None, "what `_current` is played from (kept for taking its picture)"
        ] = None
        self._artwork = Artwork()
        self._status: Status = "idle"
        self._phase: str | None = None
        self._error: str | None = None
        self._paused = False

        self._boot = secrets.token_hex(4)
        self._events = Broadcaster(self._boot)
        self._trail: StateTrail = StateTrail()
        self._reviews: set[Review] = set()
        self._closed: Annotated[bool, "close() was called: the loops stop"] = False
        self._health: HealthWatch = HealthWatch(self._clock)
        self._stats: StatsCollector = StatsCollector()
        self._stalls: int = 0
        self._rev = 0
        self._lock = asyncio.Lock()
        self._runner: asyncio.Task[None] | None = None
        self._supervisor: asyncio.Task[None] | None = None
        self._ticker: asyncio.Task[None] | None = None
        self._survey_task: asyncio.Task[None] | None = None
        self._interrupt: Annotated[
            asyncio.Future[str] | None,
            "what ended the current item early: 'skip' or 'stop'",
        ] = None
        self._ready = asyncio.Event()
        self._drops: Annotated[
            list[float], "when the stream recently dropped under playback (monotonic)"
        ] = []
        self._halt: Annotated[bool, "the queue stops after the current item"] = False

    async def start(self) -> None:
        logger.info("player starting (boot {})", self._boot)
        self._supervisor = asyncio.create_task(self._supervise(), name="discord")
        self._ticker = asyncio.create_task(self._tick(), name="ticker")

    async def close(self) -> None:
        logger.info("player closing")
        self._closed = True
        self._stats.stop()
        self._book.write_now()
        if self.device.cancel():
            logger.info("the device survey stops with the player")
        survey = self._survey_task
        if survey is not None and not survey.done():
            done, _ = await asyncio.wait({survey}, timeout=CANCEL_SECONDS)
            if not done:
                logger.warning("the device survey did not stop in time; leaving it")
        for task in (self._ticker, self._supervisor):
            if task is not None:
                _ = task.cancel()
        await self._cancel_runner()
        await self._stages.close()
        await self._engine.close()
        await self.extensions.close()
        for task in (self._ticker, self._supervisor):
            if task is not None:
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await task

    async def wait_ready(self, timeout: float | None = None) -> None:
        _ = await asyncio.wait_for(self._ready.wait(), timeout)

    async def _supervise(self) -> None:
        """Hold a Discord session open, and open another when it dies."""
        failures = fatal = 0
        while not self._closed:
            connected = refused = False
            up_since = time.monotonic()
            try:
                async with self._factory() as client:
                    self._client = client
                    await self._channels.load(client)
                    self._error = None
                    connected = True
                    up_since = time.monotonic()
                    self._ready.set()
                    self._publish()
                    await self._after_connect()
                    await client.gateway.wait()
                    raise ConnectionError("the Discord connection closed")
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("discord session ended: {}", exc)
                self._error = f"Discord: {exc}"
                if isinstance(exc, GatewayClosed) and exc.code in FATAL_CLOSE_CODES:
                    reason = CLOSE_CODE_MEANINGS.get(exc.code, str(exc))
                    self._error = f"{reason} (code {exc.code})"
                    logger.critical("{}", self._error)
                    fatal += 1
                    # a session that worked may be ended so once; not every time
                    refused = not connected or fatal >= FATAL_CLOSES_ALLOWED
                else:
                    fatal = 0
            finally:
                self._ready.clear()
                self._client = None
                await self._drop_session()
            self._publish()
            self._notice("error", self._error or "Discord connection lost")
            if refused:
                # Asking again cannot help, and repeated refused logins get noticed.
                logger.critical("not connecting again: fix it and restart")
                return
            if connected and time.monotonic() - up_since >= STABLE_SESSION_SECONDS:
                failures = 0  # only a session that lasted earns a quick reconnect
            delay = RECONNECT_BACKOFF[min(failures, len(RECONNECT_BACKOFF) - 1)]
            failures += 1
            await asyncio.sleep(delay)

    async def _drop_session(self) -> None:
        """The Discord session is gone: so is anything that rode on it, the
        stream included (an idle one has no item to notice it died)."""
        self._voice = None
        self._channel = None
        await self._cancel_runner()
        await self._stages.close()

    def state(self) -> State:
        playback = self._playback
        position = playback.position if playback is not None else 0.0
        status, phase = self._status, self._phase
        if playback is not None and not playback.started and status == "playing":
            status = "connecting"
            phase = "Seeking..." if playback.seeking else "Starting the stream..."
        return State(
            resume=self._book.offer(self._channel is not None),
            buffering=self._buffering(playback, position, status),
            boot=self._boot,
            rev=self._rev,
            status=status,
            phase=phase if status == "connecting" else None,
            ready=self._ready.is_set(),
            channel=self._channel,
            settings=self.settings,
            current=self._current,
            position=position,
            position_at=self._clock(),
            duration=playback.duration if playback is not None else None,
            seekable=playback.seekable if playback is not None else False,
            buffered=playback.buffered_until if playback is not None else None,
            queue=self.playlist.items(),
            error=self._error,
            live=self._stages.stage is not None,
            preview=self._stages.stage is not None
            and self._stages.stage.playback.preview is not None
            and self._stages.stage.playback.preview.supported,
            up_next_ready=self._up_next_ready(),
            subtitles=self._subtitles.view(),
            health=self._stream_health(playback),
            behind_live=self._behind_live(playback, position),
        )

    def _behind_live(
        self, playback: AnyPlayback | None, position: float
    ) -> float | None:
        """How far behind its broadcaster a live stream is, when it says."""
        address = self._address
        if playback is None or playback.seekable or not playback.started:
            return None
        if address is None:
            return None
        captured = self.extensions.captured_at(address, position)
        return None if captured is None else max(0.0, self._clock() - captured)

    def _up_next_ready(self) -> bool | None:
        upcoming = self.playlist.peek()
        return None if upcoming is None else self._ahead.ready(upcoming.item.id)

    def _stream_health(self, playback: AnyPlayback | None) -> Health | None:
        if playback is None or self._status not in ("playing", "paused"):
            self._health.forget()
            return None
        measured = playback.stats()
        beat = measured.connection.heartbeat if measured.connection else None
        return self._health.read(
            ready=self._ready.is_set(),
            buffering=playback.stalled,
            drops=measured.dropped_video + measured.slips,
            heartbeat_ms=beat.last_ms if beat else None,
            missed_heartbeats=(beat.sent - beat.acked) if beat else 0,
        )

    def _buffer_reading(self, playback: AnyPlayback) -> Buffering | None:
        stage = self._stages.stage
        counted = playback.buffer_bytes
        if stage is None or counted is None:
            return None
        return reading(counted[0], counted[1], stage.plan.bitrate)

    def _buffering(
        self, playback: AnyPlayback | None, position: float, status: str
    ) -> BufferingOut | None:
        stage = self._stages.stage
        if playback is None or stage is None or status != "playing":
            return None
        if not playback.started or not playback.seekable:
            return None
        duration = playback.duration
        if duration is not None and duration - position < 1.0:
            return None
        if not playback.stalled and not starved(playback.buffered_until, position):
            return None
        if playback.buffer_complete:
            return None  # ended, failed or full: there is nothing to wait for
        line = self._buffer_reading(playback)
        if line is None:
            return None
        return BufferingOut(
            have=line.have,
            need=line.need,
            eta=line.eta,
            text=line.text,
            fraction=line.fraction,
        )

    async def artwork(self) -> bytes | None:
        """A picture of what is playing now, or None when there is nothing to
        show."""
        playback, current = self._playback, self._current
        if playback is None or current is None or self._status == "idle":
            return None
        stage = self._stages.stage
        return await self._artwork.of(
            NowPlaying(
                item_id=current.id,
                position=playback.position,
                entry=self._entry,
                preview=stage.playback.preview if stage is not None else None,
                picture_on_wire=playback.started and self._phase is None,
            )
        )

    def stats(self) -> StatsOut:
        """Latency, throughput, feedback and drops, for the developer pane."""
        client = self._client
        latency = client.gateway.latency if client is not None else 0.0
        stage = self._stages.stage
        playback = self._playback
        mode = self.settings.mode
        return self._stats.collect(
            connected=self._channel is not None,
            gateway_ms=latency or None,
            playback=playback,
            plan=stage.plan if stage is not None else None,
            kind=None
            if playback is None
            else ("stream" if mode == "go_live" else "voice"),
            stalls=self._stalls,
        )

    def directory(self) -> Directory:
        return self._channels.listing()

    def subscribe(self) -> asyncio.Queue[PushMessage]:
        return self._events.subscribe(self._state_message())

    def unsubscribe(self, queue: asyncio.Queue[PushMessage]) -> None:
        self._events.unsubscribe(queue)

    def _state_message(self) -> StateMessage:
        state = self.state()
        self._trail.observe(state)
        return {"type": "state", "state": state.model_dump()}

    def _publish(self) -> None:
        self._book.write_soon()
        self._rev += 1
        self._sync_slate()
        self._events.broadcast(self._state_message())
        for review in self._reviews:
            review.nudge()

    def _notice(
        self,
        level: NoticeLevel,
        message: str,
        *,
        kind: str | None = None,
        title: str | None = None,
        ttl: float | None = None,
        count: int | None = None,
        seconds: int | None = None,
        position: int | None = None,
    ) -> None:
        self._events.notice(
            level,
            shareable(message),
            kind=kind,
            title=title,
            ttl=ttl,
            count=count,
            seconds=seconds,
            position=position,
        )

    async def _tick(self) -> None:
        while not self._closed:
            await asyncio.sleep(TICK_SECONDS)
            await self._check_session()
            if self._status == "playing":
                self._publish()

    async def _check_session(self) -> None:
        client = self._client
        if (
            client is None
            or self._voice is None
            or client.gateway.session_id == self._voice_session
        ):
            return
        logger.warning("the gateway session was replaced; the voice join is gone")
        self._notice("warning", "Discord reset the session; join the channel again")
        await self._drop_session()
        self._publish()

    def _snapshot(self) -> PlayerSnapshot | None:
        """How the player is now, for the ledger; None with no channel to tie
        it to."""
        if self._channel is None:
            return None
        playback, entry = self._playback, self._entry
        return PlayerSnapshot(
            playing=entry,
            playing_title=self._current.title if self._current else None,
            position=playback.position if playback is not None else self._entry_start,
            waiting=self.playlist.entries(),
            settings_json=self.settings.model_dump_json(),
            quality_floor=self._floor,
            paused=self._paused,
        )

    @command
    def forget_play(self, kind: str, detail: str) -> int:
        """Take one thing out of the history, every time it was played."""
        return self._book.forget(kind, detail)

    @command
    def clear_history(self) -> int:
        return self._book.forget_all()

    def _allow_adult(self, mode: str) -> None:
        self.extensions.adult = mode != "off"
        logger.info("adult sources {}", "off" if mode == "off" else f"on ({mode})")

    def _go_incognito(self, on: bool) -> None:
        """Start or stop leaving no trace: the log, the history and the saved queue."""
        set_private(on)
        self._book.incognito = on
        logger.info("incognito {}", "on" if on else "off")
        self._book.write_now()

    def history(self, limit: int = 50) -> list[PlayedOut]:
        return self._book.history(limit)

    def _play_started(self, entry: Entry) -> int | None:
        channel = self._channel
        return self._book.play_started(
            entry,
            SavedChannel(
                channel_id=channel.channel_id,
                guild_id=channel.guild_id,
                guild_name=channel.guild_name,
                channel_name=channel.channel_name,
            )
            if channel is not None
            else None,
        )

    def _play_ended(self, play: int | None, reason: str) -> None:
        playback = self._playback
        seconds = playback.position if playback is not None else 0.0
        self._book.play_ended(play, seconds, reason)

    async def _after_connect(self) -> None:
        """Connected (or connected again)."""
        saved = self._book.load_last_session()
        if saved is None or self._channel is not None:
            return
        channel = saved.channel
        if self._channels.find(channel.channel_id, channel.guild_id) is None:
            return
        self._book.resumable = saved
        if self._channels.someone_is_in(channel.channel_id):
            try:
                _ = await self.rejoin()
            except CommandError as exc:
                logger.warning("could not carry on in {}: {}", channel.channel_id, exc)
        self._publish()

    def _hold_if_left_paused(self, entry: Entry, playback: AnyPlayback) -> None:
        if entry.item.id in self._start_paused:
            self._start_paused.discard(entry.item.id)
            playback.pause()
            self._paused = True
            self._status = "paused"

    @async_command
    async def rejoin(self) -> State:
        """Go back to the channel of the last session and pick up its queue,
        the item that was playing starting where it stopped."""
        saved = self._book.resumable
        if saved is None:
            raise CommandError("there is nothing to pick up", HTTPStatus.NOT_FOUND)
        if saved.player is not None:
            try:
                restored = Settings.model_validate_json(saved.player.settings)
                if self.settings.incognito and not restored.incognito:
                    # a saved session never turns incognito off behind the person
                    restored = restored.model_copy(update={"incognito": True})
                self.settings = restored
                set_private(self.settings.incognito)
                self.extensions.adult = self.settings.adult != "off"
                self._book.incognito = self.settings.incognito
                self.extensions.prefer(self.device.preference(self.settings.hardware))
            except ValueError:
                logger.warning("the saved settings are not usable; keeping these")
        _ = await self.join(saved.channel.channel_id, saved.channel.guild_id)
        if saved.player is not None:
            self._floor = saved.player.floor

        waiting = len(self.playlist) > 0
        first = None if saved.playing is None else self._restored(saved.playing)
        if first is not None:
            self._start_at[first.item.id] = max(
                0.0, saved.position - RESUME_REWIND_SECONDS
            )
            if saved.player is not None and saved.player.paused:
                self._start_paused.add(first.item.id)
            self.playlist.add(first, front=True)
        if not waiting:
            restored = [self._restored(i) for i in saved.queue]
            self.playlist.add_many([e for e in restored if e is not None])
        self._publish()
        self._kick()
        return self.state()

    @async_command
    async def join(self, channel_id: str, guild_id: str | None = None) -> State:
        async with self._lock:
            client = self._client
            if client is None:
                raise CommandError("not connected to Discord yet")
            found = self._channels.find(channel_id, guild_id)
            if found is None:
                raise CommandError("unknown voice channel", HTTPStatus.NOT_FOUND)
            guild_id, names = found
            self._keep_playing_item_for_the_next_channel()
            await self._leave_locked()
            try:
                self._voice = await self._engine.join(
                    client, channel_id, guild_id, region=self._wire.region
                )
            except Exception as exc:
                raise CommandError(
                    f"could not join: {exc}", HTTPStatus.BAD_GATEWAY
                ) from exc
            self._voice_session = client.gateway.session_id
            guild_name, channel_name = names
            self._channel = Channel(
                guild_id=guild_id,
                channel_id=channel_id,
                guild_name=guild_name,
                channel_name=channel_name,
            )
            self._book.joined(
                SavedChannel(
                    channel_id=channel_id,
                    guild_id=guild_id,
                    guild_name=guild_name,
                    channel_name=channel_name,
                )
            )
        self._publish()
        self._kick()
        return self.state()

    def _keep_playing_item_for_the_next_channel(self) -> None:
        """Put the item being played back at the front of the queue."""
        playback, entry = self._playback, self._entry
        if playback is None or entry is None:
            return
        self.playlist.add(entry, front=True)
        self._start_at[entry.item.id] = max(0.0, playback.position)
        if self._paused:
            self._start_paused.add(entry.item.id)

    @async_command
    async def leave(self) -> State:
        """Leave on purpose. Unlike a restart or a lost connection, this means
        the session is over: nothing is offered back afterwards."""
        async with self._lock:
            await self._leave_locked()
            self._book.left_on_purpose()
        self._publish()
        return self.state()

    async def _leave_locked(self) -> None:
        await self._cancel_runner()
        await self._stages.close()
        self._floor = None
        voice, self._voice, self._channel = self._voice, None, None
        if voice is not None:
            with contextlib.suppress(Exception):
                await voice.leave()

    @command
    def update_settings(self, update: SettingsUpdate) -> State:
        mode = update.mode or self.settings.mode
        codec = update.codec or self.settings.codec
        profile = update.profile or self.settings.profile
        if codec != "auto" and codec not in VIDEO_CODECS:
            raise CommandError(
                f"unknown codec {codec!r}", HTTPStatus.UNPROCESSABLE_ENTITY
            )
        before = self.settings
        self.settings = Settings(
            mode=mode,
            codec=codec,
            profile=profile,
            resolution=update.resolution or before.resolution,
            fps=update.fps or before.fps,
            keep_open=(
                before.keep_open if update.keep_open is None else update.keep_open
            ),
            autoplay=(before.autoplay if update.autoplay is None else update.autoplay),
            adult=update.adult or before.adult,
            incognito=(
                before.incognito if update.incognito is None else update.incognito
            ),
            subtitles=update.subtitles or before.subtitles,
            subtitle_languages=(
                before.subtitle_languages
                if update.subtitle_languages is None
                else update.subtitle_languages
            ),
            hardware=update.hardware or before.hardware,
        )
        if self.settings.hardware != before.hardware:
            logger.info("hardware encoding and decoding {}", self.settings.hardware)
            self.extensions.prefer(self.device.preference(self.settings.hardware))
        if (self.settings.subtitles, self.settings.subtitle_languages) != (
            before.subtitles,
            before.subtitle_languages,
        ):
            self._subtitles.settings_changed(self.settings)
        if self.settings.adult != before.adult:
            self._allow_adult(self.settings.adult)
        if self.settings.incognito != before.incognito:
            self._go_incognito(self.settings.incognito)
        if self.settings.autoplay != before.autoplay:
            logger.info("autoplay {}", "on" if self.settings.autoplay else "off")
            if self._entry is not None:
                self._line_up_next(self._entry)
        if (settings_plan(self.settings), stage_key(self.settings)) != (
            settings_plan(before),
            stage_key(before),
        ):
            self._floor = None
            self._restage()
        elif (
            self._stages.stage is not None
            and not self.settings.keep_open
            and self._runner is None
        ):
            self._background(self._close_stage_and_publish())
        self._publish()
        return self.state()

    @command
    def set_subtitles(self, choice: SubtitleChoice) -> State:
        """Show a track of the item playing; "auto" and "off" are also kept as the
        default for the items after it."""
        try:
            self._subtitles.choose(
                self._entry.item.id if self._entry is not None else None, choice.track
            )
        except SubtitleUnavailable as exc:
            raise CommandError(str(exc), HTTPStatus.CONFLICT) from None
        if choice.track in ("auto", "off") and choice.track != self.settings.subtitles:
            self.settings = self.settings.model_copy(update={"subtitles": choice.track})
        self._publish()
        return self.state()

    def _redraw_buffered(self) -> None:
        """The subtitles on screen changed: frames already made have the old ones."""
        playback = self._playback
        if playback is not None and playback.refresh() is not None:
            logger.info("subtitles changed: making the picture again from here")

    def _line_up_next(self, entry: Entry) -> None:
        """If autoplay is on and nothing is queued, ask what follows `entry`."""
        if not self.settings.autoplay or len(self.playlist):
            return
        self._background(self._queue_follow_up(entry, self._stops))

    async def _queue_follow_up(self, entry: Entry, stops: int) -> None:
        with context(item=entry.item.title, item_id=entry.item.id):
            found = await self._autoplay.after(entry)
            # Someone may have queued something, or turned autoplay off, while
            # the source was being asked.
            if found is None or len(self.playlist) or not self.settings.autoplay:
                return
            playing = self._entry
            if stops != self._stops or (playing is not None and playing is not entry):
                logger.info("not queueing what follows: something else came first")
                return
            self.playlist.add(found)
            self._publish()
            self._kick()  # it ended (or was skipped) while the source was asked

    def _restored(self, item: SavedItem) -> Entry | None:
        """A queue entry again from a saved one (None for a link from an adult
        source while those are off); where it is from is asked again."""
        kind = "file" if item.kind == "file" else "url"
        if kind == "url" and self.extensions.blocked(item.target) is not None:
            logger.info("left out of the queue: adult sources are off")
            return None
        site, adult = (
            self._intake.source_of(item.target) if kind == "url" else (None, False)
        )
        shown = Item(
            id=self.playlist.new_id(),
            title=item.title,
            kind=kind,
            detail=item.detail,
            site=site,
            adult=adult,
        )
        return Entry(
            item=shown, target=item.target, resolve=item.resolve, titled=item.titled
        )

    def _caps(self) -> Recommendation | None:
        return self.device.recommendation(self.settings.hardware)

    def diagnostics(self) -> DiagnosticsStatus:
        """The device survey: running, or the last one and what it advised, and
        whether one may start now."""
        status = self.device.status()
        if status.can_start and self._runner is not None:
            return status.model_copy(update={"can_start": False, "blocked": PLAYING})
        return status

    @command
    def start_diagnostics(self) -> DiagnosticsStatus:
        """Survey this machine's encoders and decoders, in child processes."""
        status = self.diagnostics()
        if not status.can_start or not self.device.begin():
            raise CommandError(
                status.blocked or "a survey is already running", HTTPStatus.CONFLICT
            )
        self._survey_task = asyncio.create_task(self._survey_alone(), name="survey")
        return self.diagnostics()

    async def _survey_alone(self) -> None:
        """Survey with nothing else on the encoders: an idle stream is closed
        for the while (timing it alongside would skew what is measured)."""
        if self._stages.stage is not None and self._runner is None:
            logger.info("closing the idle stream while the device is surveyed")
            await self._stages.close()
        await self.device.run(self._publish, self._surveyed)

    @command
    def cancel_diagnostics(self) -> DiagnosticsStatus:
        if not self.device.cancel():
            raise CommandError("no survey is running", HTTPStatus.CONFLICT)
        return self.diagnostics()

    def _surveyed(self) -> None:
        """The survey ended: apply what it found (only if it finished and hardware
        is on), and bring back an idle stream closed for it."""
        done = self.device.status().state == "done"
        if done and self.settings.hardware == "auto":
            self.extensions.prefer(self.device.preference("auto"))
            self._floor = None
            self._restage()
        if self._stages.stage is None and self._runner is None:
            self._background(self._reopen_idle())
        self._publish()

    def _background(self, work: Coroutine[object, object, None]) -> None:
        """Run `work` with nobody awaiting it, keeping it from being collected."""
        task = asyncio.create_task(work)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def _restage(self) -> None:
        """The open stream no longer matches the settings: reopen it."""
        if self._stages.stage is None:
            return
        if self._interrupt is not None and not self._interrupt.done():
            self._interrupt.set_result("restage")
        elif self._runner is None:
            self._background(self._reopen_idle())

    async def _reopen_idle(self) -> None:
        wanted = self._voice is not None and self.settings.keep_open
        if not wanted or not self._video_mode():
            # Voice only: nothing is streamed, however the stream was closed.
            await self._stages.close()
        elif self._voice is not None and self._runner is None:
            try:
                _ = await self._stages.ensure(self._voice)
            except Exception as exc:
                logger.warning("could not reopen the stream: {}", exc)
                self._notice(
                    "error", f"Could not reopen the stream: {exc}", kind="error"
                )
        self._publish()

    async def _settle_idle(self, voice: AnyVoice) -> None:
        """An idle stream goes back to its usual size: one an item was passed
        through at would keep the encoder busy for a status screen."""
        try:
            _ = await self._stages.ensure(voice)
        except Exception as exc:
            logger.warning("could not settle the idle stream: {}", exc)

    async def _close_stage_and_publish(self) -> None:
        await self._stages.close()
        self._publish()

    @async_command
    async def enqueue(self, request: EnqueueRequest) -> State:
        if (request.url is None) == (request.file is None):
            raise CommandError(
                "give exactly one of url and file", HTTPStatus.UNPROCESSABLE_ENTITY
            )
        if request.url is not None:
            url = request.url.strip()
            entry = self._intake.link(url, request.title)
            if await self._intake.is_playlist(entry, url, request.playlist):
                await self._enqueue_playlist(url, request)
                return self.state()
            if entry.resolve and not entry.titled:
                entry = await self._intake.quick_name(entry)
        else:
            assert request.file is not None
            entry = await self._intake.measured(
                self._intake.file(request.file, request.title)
            )
        self.playlist.add(entry, front=request.play_next)
        self._notice(
            "success",
            entry.item.title,
            kind="queued",
            title="Playing next" if request.play_next else "Added to the queue",
            position=len(self.playlist),
        )
        self._publish()
        self._kick()
        if entry.resolve and not entry.titled:
            self._background(self._learn_name(entry))
        return self.state()

    async def listing(self, url: str) -> ListingOut:
        """What a link holds, for the person to choose from; one thing is said so."""
        url = url.strip()
        entry = self._intake.link(url, None)
        if not await self._intake.is_playlist(entry, url, False):
            return ListingOut(multiple=False)
        found = await self._intake.listing(url)
        return ListingOut(
            multiple=True,
            title=found.title,
            truncated=found.truncated,
            entries=[
                ListingEntry(url=v.url, title=v.title, duration=v.duration)
                for v in found.videos
            ],
        )

    @async_command
    async def enqueue_many(self, request: EnqueueManyRequest) -> State:
        """Queue what was picked from a listing, in order, as one notice."""
        entries = [
            self._intake.with_duration(
                self._intake.link(chosen.url.strip(), chosen.title), chosen.duration
            )
            for chosen in request.items
        ]
        self.playlist.add_many(entries, front=request.play_next)
        count = len(entries)
        self._notice(
            "success",
            request.title or entries[0].item.title,
            kind="playlist",
            title=f"Added {count} item{'s' if count != 1 else ''} to the queue",
            count=count,
        )
        self._publish()
        self._kick()
        return self.state()

    async def _learn_name(self, entry: Entry) -> None:
        """Queue first, name later: a link is added at once under its address and
        takes its title and length when yt-dlp has read the page."""
        learned = await self._intake.named(entry)
        if not learned.titled:
            return
        item = learned.item
        if not self.playlist.describe(item.id, item.title, item.duration):
            current = self._current
            if current is None or current.id != item.id or self._entry is None:
                return
            if self._entry.titled:
                return
            self._current = current.model_copy(
                update={"title": item.title, "duration": item.duration}
            )
        self._publish()

    async def _enqueue_playlist(self, url: str, request: EnqueueRequest) -> None:
        entries, listing = await self._intake.playlist_pages(url)
        self.playlist.add_many(entries, front=request.play_next)
        count = len(entries)
        self._notice(
            "success",
            (listing.title or "playlist")
            + (f" (the first {count})" if listing.truncated else ""),
            kind="playlist",
            title=f"Added {count} item{'s' if count != 1 else ''} to the queue",
            count=count,
        )
        self._publish()
        self._kick()

    @command
    def remove(self, item_id: str) -> State:
        if not self.playlist.remove(item_id):
            raise CommandError("not in the queue", HTTPStatus.NOT_FOUND)
        self._publish()
        return self.state()

    @command
    def move(self, item_id: str, to: int) -> State:
        if not self.playlist.move(item_id, to):
            raise CommandError("not in the queue", HTTPStatus.NOT_FOUND)
        self._publish()
        return self.state()

    @command
    def clear(self) -> State:
        self.playlist.clear()
        self._publish()
        return self.state()

    @async_command
    async def play(self) -> State:
        """Start the queue if nothing is playing."""
        if self._voice is None:
            raise CommandError("join a voice channel first")
        if not len(self.playlist) and self._runner is None:
            raise CommandError("the queue is empty")
        self._kick()
        return self.state()

    @command
    def pause(self) -> State:
        playback = self._require_playback()
        playback.pause()
        self._paused = True
        self._status = "paused"
        self._publish()
        return self.state()

    @command
    def resume(self) -> State:
        playback = self._require_playback()
        playback.resume()
        self._paused = False
        self._status = "playing"
        self._publish()
        return self.state()

    @async_command
    async def stop(self) -> State:
        """End the current item. The queue is kept."""
        self._stops += 1
        await self._cancel_runner()
        self._publish()
        return self.state()

    @async_command
    async def to_live_edge(self) -> State:
        """Rejoin a live stream at its newest moment."""
        playback = self._require_playback()
        if playback.seekable:
            raise CommandError("only a live stream has a live edge")
        self._interrupt_current("live_edge")
        return self.state()

    @async_command
    async def skip(self) -> State:
        if self._runner is None:
            raise CommandError("nothing is playing")
        self._interrupt_current("skip")
        return self.state()

    @command
    def seek(self, position: float | None, delta: float | None) -> State:
        playback = self._require_playback()
        if not playback.seekable:
            raise CommandError("this cannot seek")
        if (position is None) == (delta is None):
            raise CommandError(
                "give exactly one of position and delta",
                HTTPStatus.UNPROCESSABLE_ENTITY,
            )
        if position is not None:
            _ = playback.seek(position)
        else:
            assert delta is not None
            _ = playback.skip(delta)
        self._publish()
        return self.state()

    def _require_playback(self) -> AnyPlayback:
        if self._playback is None:
            raise CommandError("nothing is playing")
        return self._playback

    def _kick(self) -> None:
        """Start working through the queue if it is not already; playback comes
        before a device survey, which stops after the probe in hand."""
        if self._runner is None and self._voice is not None and len(self.playlist) > 0:
            if self.device.cancel():
                logger.info("playback starts: stopping the device survey")
            self._runner = asyncio.create_task(self._run_queue(), name="queue")

    async def _cancel_runner(self) -> None:
        runner, self._runner = self._runner, None
        if runner is not None and runner is not asyncio.current_task():
            _ = runner.cancel()
            done, _pending = await asyncio.wait({runner}, timeout=CANCEL_SECONDS)
            if not done:
                logger.warning("the player did not stop within {:.0f}s", CANCEL_SECONDS)
            elif not runner.cancelled() and runner.exception() is not None:
                logger.opt(exception=runner.exception()).error(
                    "the player stopped with an error"
                )
        if self._runner is None:
            # not if something queued meanwhile has started the next runner
            self._reset_playing()

    def _reset_playing(self, keep_error: bool = False) -> None:
        """Nothing is playing; why the last item failed stays up if `keep_error`."""
        self._playback = None
        self._current = self._entry = None
        self._paused = False
        self._status = "idle"
        self._phase = None
        if not (keep_error and self._slate_kind == "error"):
            self._slate_kind, self._slate_detail = "idle", ""

    def _interrupt_current(self, why: str) -> None:
        if self._interrupt is not None and not self._interrupt.done():
            self._interrupt.set_result(why)

    async def _run_queue(self) -> None:
        try:
            while True:
                halted = await self._work_through_queue()
                if (
                    self._runner is asyncio.current_task()
                    and not self.settings.keep_open
                ):
                    await self._stages.close()
                elif self._stages.stage is not None and self._voice is not None:
                    await self._settle_idle(self._voice)
                # Queued while winding down: `_kick` saw this runner and left it be.
                if halted or not len(self.playlist) or self._voice is None:
                    break
                if self._runner is not asyncio.current_task():
                    break
                logger.info("more was queued while winding down; carrying on")
        finally:
            mine = self._runner is asyncio.current_task()
            if mine:
                self._runner = None
            # A runner cancelled for a new one must not reset what the new one does.
            if mine or self._runner is None:
                self._ahead.drop()
                self._reset_playing(keep_error=True)  # a stop clears it after
                self._publish()

    async def _work_through_queue(self) -> bool:
        """Play what is queued until it runs out; True if playback was stopped
        with items left (the stream kept dropping)."""
        resume: tuple[Entry, float] | None = None
        while True:
            if resume is not None:
                entry, start = resume
                resume = None
            else:
                entry = self.playlist.pop_next()
                start = self._start_at.pop(entry.item.id, 0.0) if entry else 0.0
            self._entry_start = start
            if entry is None or self._voice is None:
                return False
            with playing(
                item=entry.item.title,
                item_id=entry.item.id,
                channel=self._channel.channel_id if self._channel else "-",
            ):
                again = await self._play_entry(self._voice, entry, start)
            if self._halt:
                self._halt = False
                return True
            if again is not None:
                resume = (entry, again)

    def _video_mode(self) -> bool:
        return self.settings.mode != "audio"

    def _retune_message(self, plan: VideoPlan) -> Message:
        return Message(
            kind="loading",
            headline="Changing quality",
            detail=f"{plan.height}p at {plan.fps} fps",
            upcoming=(),
            queued=len(self.playlist.items()),
            channel=channel_label(self._channel),
        )

    def _slate_message(self) -> Message:
        return status_message(
            self._slate_kind,
            self._slate_detail,
            self.playlist.items(),
            self._channel,
        )

    def _sync_slate(self) -> None:
        """Keep the status screen in step with the queue and what is loading."""
        stage = self._stages.stage
        if stage is not None and not stage.playback.stalled:
            stage.art.show(self._slate_message())

    def _show_slate(self, kind: Kind, detail: str = "") -> None:
        # Drawn into the stream: everyone watching sees it.
        self._slate_kind, self._slate_detail = kind, shareable(detail)
        stage = self._stages.stage
        if stage is not None:
            stage.art.show(self._slate_message())

    async def _play_entry(
        self, voice: AnyVoice, entry: Entry, start: float = 0.0
    ) -> float | None:
        """Play one item. Returns where to pick it up again if the stream had
        to be reopened under it, else None."""
        stage = self._announce(entry)
        loop = asyncio.get_running_loop()
        ended: asyncio.Future[str] = loop.create_future()
        # Skip, restage and the rest reach the item from here, even while it opens.
        self._interrupt = ended
        source = await self._open_unless(entry, ended)
        if source is None:
            self._interrupt = None
            return _resume_from(ended, start)
        play: int | None = None
        started = False
        how = "failed"
        # From here the item owns the source: every way out closes it.
        try:
            self._address = source.opened.video
            self._line_up_next(entry)
            if not self._engine.remote:  # Straw Player cannot draw them yet
                await self._subtitles.attach(entry, source, self.settings)
            if ended.done():
                logger.info("{} while getting ready; not playing it", ended.result())
                return _resume_from(ended, start)
            if not entry.titled and source.title:
                self._current = entry.item.model_copy(update={"title": source.title})
            if self._video_mode():
                try:
                    stage = await self._connect_stage(voice, source, stage)
                except _StageUnavailable:
                    stage = None  # the reason is on the slate: leave it there
                    return None
                if ended.done():
                    logger.info("{} while connecting; not playing it", ended.result())
                    return _resume_from(ended, start)
            self._phase = "Connecting to Discord..."
            self._publish()

            play, started = self._play_started(entry), True
            if stage is None:
                reason = await self._play_audio(voice, source, ended, entry)
            else:
                reason = await self._play_on_stage(stage, source, ended, entry, start)
            logger.info("{}: {}", hidden(entry.item.title), reason)
            how = REASONS.get(reason, reason)
            if reason == FAILED:
                self._fail(f"{entry.item.title}: it kept failing to play")
            if reason == "restage":
                return self._picked_up(entry)
            if reason == "live_edge":
                return 0.0
        except asyncio.CancelledError:
            how = "stopped"
            raise
        except Exception as exc:
            logger.exception("playback of {} failed", entry.item.title)
            self._fail(f"{entry.item.title}: {exc}")
        finally:
            if started:
                self._play_ended(play, how)
            self._interrupt = None
            self._playback = None
            self._address = None
            self._current = self._entry = None
            self._subtitles.detach()
            source.discard()
            self._through = None
            if stage is not None and self._stages.stage is stage:
                self._back_to_slate(stage)
        return None

    def _picked_up(self, entry: Entry) -> float:
        """Where an item reopened under it starts again: where it was, paused if
        it was; a live stream is not repositioned (it rejoins where it is now)."""
        if self._paused:
            self._start_paused.add(entry.item.id)
        return self._last_position if self._last_seekable else 0.0

    def _announce(self, entry: Entry) -> Stage | None:
        """Show that `entry` is being opened; returns the open stage, if any."""
        self._current, self._entry = entry.item, entry
        self._status = "connecting"
        self._error = None
        self._phase = _opening_phase(entry)
        stage = self._stages.stage if self._video_mode() else None
        if self._video_mode():
            self._show_slate(
                "loading", f"{entry.item.title} - {self._phase.rstrip('.')}"
            )
        self._publish()
        return stage

    async def _open_unless(
        self, entry: Entry, ended: asyncio.Future[str]
    ) -> Source | None:
        """The source of `entry`, unless the item is skipped while it opens; a
        source that arrives after that is discarded, not left running."""
        opening = asyncio.ensure_future(self._take_source(entry))
        try:
            _ = await asyncio.wait(
                {opening, ended}, return_when=asyncio.FIRST_COMPLETED
            )
        except asyncio.CancelledError:
            # Stopped: the thread opening it cannot be cancelled; its result is closed.
            opening.add_done_callback(_discard_late)
            raise
        if ended.done():
            # Skipped, even if it opened meanwhile: what it opened or why it could
            # not is no business of whatever plays next.
            logger.info("{} while opening; dropping what it opens", ended.result())
            opening.add_done_callback(_discard_late)
            return None
        try:
            return opening.result()
        except (SourceUnavailable, OSError, ValueError) as exc:
            self._fail(f"{entry.item.title}: {exc}")
        except Exception as exc:
            logger.exception("opening {} failed", entry.item.title)
            self._fail(f"{entry.item.title}: {exc}")
        return None

    async def _connect_stage(
        self, voice: AnyVoice, source: Source, stage: Stage | None
    ) -> Stage:
        """Make sure a stream is open that suits `source`."""
        self._phase = "Connecting to Discord..."
        self._publish()
        try:
            self._through = self._passthrough(source)
            if self._through is None and self._grow_for(source) and stage is not None:
                self._phase = "Raising the stream quality..."
                self._publish()
            return await self._stages.ensure(voice)
        except asyncio.CancelledError:
            source.discard()
            raise
        except Exception as exc:
            logger.exception("could not open the stream")
            source.discard()
            self._fail(f"could not start the stream: {exc}")
            raise _StageUnavailable from exc

    def _accel_for(self, source: Source, plan: VideoPlan) -> Acceleration:
        """The encoder and decoder for this item: the usual ones, or those the
        survey measured for turning a source this big into the stream's size."""
        video = _decoded_video(source)
        native = None if video is None else (video.width, video.height, video.fps)
        accel = self.device.acceleration_for(
            self.settings.hardware, native, (plan.width, plan.height, plan.fps)
        )
        if accel != self.device.acceleration(self.settings.hardware):
            logger.info(
                "this item is bigger than the stream: decoding on {}, encoding on {}",
                accel.decoder_for(H264_FAMILY),
                accel.encoder,
            )
        return accel

    def _passthrough(self, source: Source) -> tuple[int, int, int] | None:
        """The stream's size for sending this item's pictures as they are: no
        decode or encode, so even a Pi keeps 1080p60. None if it must re-encode."""
        video = _decoded_video(source)
        if video is None or source.overlay is not None or self._engine.remote:
            return None  # Straw Player encodes everything it sends
        point = passthrough_point(self.settings, video, self.settings.codec)
        if point is not None:
            logger.info("this item is sent as it is, at {}x{}@{}", *point)
        return point

    def _grow_for(self, source: Source) -> bool:
        """With "auto" quality, the stream must be big enough for this item."""
        video = _decoded_video(source)
        if video is None:
            return False
        grown = grow_floor(
            self.settings,
            self._floor,
            (video.width, video.height, video.fps),
            self._caps(),
        )
        if grown is None:
            return False
        logger.info("the stream grows to {}x{}@{} for this item", *grown)
        self._floor = grown
        return True

    def _back_to_slate(self, stage: Stage) -> None:
        if stage.playback.controls.paused:
            stage.playback.resume()
        if self._slate_kind != "error":  # why it failed stays until what comes next
            self._slate_kind, self._slate_detail = "idle", ""
        stage.art.show(self._slate_message())
        stage.playback.play_source(stage.slate)

    async def _play_on_stage(
        self,
        stage: Stage,
        source: Source,
        ended: asyncio.Future[str],
        entry: Entry,
        start: float,
    ) -> str:
        loop = asyncio.get_running_loop()
        playback = stage.playback
        assert playback.codec is not None
        _ = source.configure(
            playback.codec,
            profile=self.settings.profile,
            plan=stage.plan,
            accel=self._accel_for(source, stage.plan),
        )
        if start > 0:
            _ = source.seek(start)
        playback.play_source(source, start=start)
        self._playback = playback
        self._status = "playing"
        self._phase = None
        self._hold_if_left_paused(entry, playback)
        self._publish()

        def finished() -> None:
            how = FAILED if playback.controls.failure else "finished"
            _ = loop.call_soon_threadsafe(_settle, ended, how)

        playback.when_finished(finished)
        gateway = asyncio.ensure_future(self._gateway_lost())
        media = (
            None
            if playback.lost is None
            else asyncio.ensure_future(_lost(playback.lost))
        )
        stop_review = self._start_review(playback)
        try:
            reason = await self._wait_for(ended, gateway, media)
        finally:
            _ = gateway.cancel()
            if media is not None:
                _ = media.cancel()
            stop_review()
        self._last_position = playback.position
        self._last_seekable = playback.seekable
        if reason == MEDIA_LOST:
            return await self._after_drop(entry)
        return reason

    async def _after_drop(self, entry: Entry) -> str:
        """The stream died while the gateway lives: reopen it after a wait that
        grows with each recent drop, or stop once it keeps dropping."""
        # Skip and stop still reach the item while the stream closes and waits.
        waiting: asyncio.Future[str] = asyncio.get_running_loop().create_future()
        self._interrupt = waiting
        await self._stages.close()
        if waiting.done():
            return waiting.result()
        now = time.monotonic()
        self._drops = [t for t in self._drops if now - t < DROPS_WINDOW_SECONDS]
        self._drops.append(now)
        if len(self._drops) >= DROPS_ALLOWED:
            logger.error(
                "the Go Live connection dropped {} times in {:.0f} s; stopping",
                len(self._drops),
                now - self._drops[0],
            )
            self._drops.clear()
            self._notice(
                "error",
                "The stream keeps dropping; stopped. Press play to try again",
                kind="error",
            )
            self.playlist.add(entry, front=True)
            if self._last_seekable:
                self._start_at[entry.item.id] = max(0.0, self._last_position)
            self._halt = True
            return GAVE_UP
        delay = REOPEN_BACKOFF_SECONDS * (1 << (len(self._drops) - 1))
        logger.warning(
            "the Go Live connection was lost; reopening the stream in {:.0f} s", delay
        )
        self._notice("error", "The stream dropped; reopening it", kind="error")
        _ = await asyncio.wait({waiting}, timeout=delay)
        return waiting.result() if waiting.done() else "restage"

    async def _play_audio(
        self,
        voice: AnyVoice,
        source: Source,
        ended: asyncio.Future[str],
        entry: Entry,
    ) -> str:
        """Audio-only has no picture to keep up between items, so it still
        opens and closes a voice playback per item."""
        loop = asyncio.get_running_loop()
        async with voice.open_audio(
            source, codec=self.settings.codec, repeat=False
        ) as playback:
            if ended.done():
                logger.info("{} while the sound opened; not playing it", ended.result())
                return ended.result()
            self._playback = playback
            self._status = "playing"
            self._phase = None
            self._hold_if_left_paused(entry, playback)
            self._publish()

            def finished() -> None:
                how = FAILED if playback.controls.failure else "finished"
                _ = loop.call_soon_threadsafe(_settle, ended, how)

            playback.when_finished(finished)
            gateway = asyncio.ensure_future(self._gateway_lost())
            stop_review = self._start_review(playback)
            try:
                return await self._wait_for(ended, gateway)
            finally:
                _ = gateway.cancel()
                stop_review()

    async def _take_source(self, entry: Entry) -> Source:
        return await self._ahead.take(entry)

    def watch(self) -> "AsyncGenerator[bytes]":
        """Pictures of the stream as it is sent."""
        stage = self._stages.stage
        if stage is None or stage.playback.preview is None:
            raise CommandError("no stream is open to watch")
        preview = stage.playback.preview
        if not preview.supported:
            raise CommandError("this codec cannot be previewed in the browser")
        return preview_frames(preview, lambda: self._stages.stage is stage)

    async def _wait_for(
        self,
        ended: asyncio.Future[str],
        gateway: asyncio.Future[None],
        media: asyncio.Future[None] | None = None,
    ) -> str:
        watched: set[asyncio.Future[str] | asyncio.Future[None]]
        watched = {ended, gateway} if media is None else {ended, gateway, media}
        done, _ = await asyncio.wait(watched, return_when=asyncio.FIRST_COMPLETED)
        if ended in done:
            return ended.result()
        if gateway in done:
            raise ConnectionError("lost the Discord connection")
        return MEDIA_LOST

    def _start_review(self, playback: AnyPlayback) -> Callable[[], None]:
        """Act on playback progress when it matters; returns how to stop."""
        progress = _Progress(flowing=playback.started)
        review = Review(
            asyncio.get_running_loop(), lambda: self._review(playback, progress)
        )
        stop_watching = playback.timeline.watch_started(review.nudge_from_thread)
        self._reviews.add(review)
        review.nudge()

        def stop() -> None:
            stop_watching()
            review.stop()
            self._reviews.discard(review)

        return stop

    def _review(self, playback: AnyPlayback, progress: _Progress) -> float | None:
        if playback.started != progress.flowing:
            progress.flowing = playback.started
            self._publish()
        return earliest(
            self._review_buffer(playback, progress),
            self._review_milestones(playback, progress),
        )

    def _review_buffer(
        self, playback: AnyPlayback, progress: _Progress
    ) -> float | None:
        now = self._clock()
        position = playback.position
        if playback.stalled:
            return self._review_stall(playback)
        if self._buffering(playback, position, self._status) is None:
            progress.starved_since = None
            if progress.waiting_since is not None:
                progress.waiting_since = None
                self._publish()
            if playback.controls.paused or not playback.started:
                return None
            buffered = playback.buffered_until
            return starvation_delay(None if buffered is None else buffered - position)
        if progress.starved_since is None:
            progress.starved_since = now
        if progress.waiting_since is None or now - progress.waiting_since >= (
            BUFFERING_REFRESH
        ):
            progress.waiting_since = now
            self._publish()
        waited = now - progress.starved_since
        if self._stages.stage is not None and self._video_mode():
            if waited >= self.tuning.stall_after:
                progress.starved_since = None
                self._begin_stall(playback)
                return BUFFERING_REFRESH
            return min(BUFFERING_REFRESH, self.tuning.stall_after - waited)
        return BUFFERING_REFRESH

    def _review_stall(self, playback: AnyPlayback) -> float | None:
        """While the buffering screen is up: keep its numbers moving, and take
        it down once enough has refilled."""
        if playback.buffer_complete:
            logger.info("nothing more will come into the buffer unread; resuming")
            self._end_stall(playback)
            return None
        line = self._buffer_reading(playback)
        short = self._buffering(playback, playback.position, "playing")
        if line is None or short is None or line.eta == 0.0:
            self._end_stall(playback)
            return None
        self._show_buffering(playback, line, live=True)
        self._publish()
        return BUFFERING_REFRESH

    def _review_milestones(
        self, playback: AnyPlayback, progress: _Progress
    ) -> float | None:
        duration = playback.duration
        if duration is None or not playback.seekable or not progress.flowing:
            return None
        if playback.controls.paused:
            return None
        remaining = duration - playback.position
        queued = len(self.playlist) > 0
        if remaining <= self.tuning.prefetch and queued:
            self._ahead.start(self.playlist.peek(), self._stages.stage, self.settings)
        if remaining <= self.tuning.up_next and not progress.announced:
            following = self.playlist.peek()
            if following is not None:
                progress.announced = True
                self._notice(
                    "info",
                    following.item.title,
                    kind="upnext",
                    title="Up next",
                    ttl=min(self.tuning.up_next, max(4.0, remaining)),
                    seconds=round(max(0.0, remaining)),
                )
        return milestone_delay(
            remaining,
            queued=queued,
            announced=progress.announced,
            prefetch=self.tuning.prefetch,
            up_next=self.tuning.up_next,
        )

    def _begin_stall(self, playback: AnyPlayback) -> None:
        self._stalls += 1
        stage = self._stages.stage
        line = self._buffer_reading(playback)
        if stage is None or line is None:
            return
        logger.info(
            "starved: {}; putting the buffering screen on the stream", line.text
        )
        self._show_buffering(playback, line, live=False)
        if playback.stall(stage.slate):
            self._publish()
        else:
            self._sync_slate()

    def _end_stall(self, playback: AnyPlayback) -> None:
        _ = playback.unstall()
        self._sync_slate()
        self._publish()

    def _show_buffering(
        self, playback: AnyPlayback, line: Buffering, *, live: bool
    ) -> None:
        stage = self._stages.stage
        item = self._current
        if stage is None or item is None:
            return
        codec = (
            playback.codec.name if playback.codec is not None else self.settings.codec
        )
        plan = stage.plan
        stream = f"{plan.width}x{plan.height} - {codec}"
        stream += f" - {plan.bitrate / 1e6:.1f} Mbps"
        message = buffering_message(
            title=item.title,
            stream=stream,
            position=playback.position,
            duration=playback.duration,
            reading=line,
            channel=self._channel,
        )
        if live:
            stage.art.update(message)
        else:
            stage.art.show(message)

    async def _gateway_lost(self) -> None:
        client = self._client
        if client is not None:
            await client.gateway.ended()

    def _fail(self, message: str) -> None:
        message = shareable(message)
        logger.error("playback failed, shown to the user: {}", message)
        self._error = message
        if self._video_mode():
            self._show_slate("error", message)
        self._notice("error", message, kind="error", title="Could not play")
        self._publish()


async def _lost(event: asyncio.Event) -> None:
    _ = await event.wait()


def _discard_late(opening: "asyncio.Future[Source]") -> None:
    """A source that opened after its item was skipped: close it."""
    if opening.cancelled():
        return
    failure = opening.exception()
    if failure is not None:
        logger.info("a skipped item could not be opened either: {}", failure)
        return
    logger.debug("discarding a source that opened after its item moved on")
    opening.result().discard()


def _decoded_video(source: Source) -> ProbedVideo | None:
    """The first video stream: the one the source decodes, so every policy for the
    item (pass-through, size, hardware) is chosen for the same stream."""
    return next(iter(source.probe.video), None)


def _resume_from(ended: "asyncio.Future[str]", start: float) -> float | None:
    """Where to pick an interrupted item up: only a restage comes back to it."""
    return start if ended.done() and ended.result() == "restage" else None


class _StageUnavailable(Exception):
    """The stream could not be opened for the item; the reason was shown."""


def _opening_phase(entry: Entry) -> str:
    if entry.resolve:
        return "Looking the link up..."
    if entry.item.kind == "file":
        return "Opening the file..."
    return "Opening the link..."


def _settle(future: asyncio.Future[str], value: str) -> None:
    if not future.done():
        future.set_result(value)


async def iter_messages(
    controller: Controller, queue: asyncio.Queue[PushMessage]
) -> AsyncIterator[PushMessage]:
    try:
        while True:
            yield await queue.get()
    finally:
        controller.unsubscribe(queue)
