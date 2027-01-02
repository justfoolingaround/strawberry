"""`Playback`: one player's media, followed and commanded.
State: the last `playerUpdate`, moved along. Commands answer now, then go by REST."""

import asyncio
import contextlib
import time
from collections.abc import Awaitable, Callable
from typing import final

from strawberry_cord.client import PlayerClient, PlayerError
from strawberry_cord.constants import PREVIEW_POLL_SECONDS, SLATE_REFRESH_SECONDS
from strawberry_cord.logs import get_logger
from strawberry_cord.models import (
    CodecName,
    ConnectionLostEvent,
    GuildMessage,
    KeyframeRequestedEvent,
    PlanPatch,
    Player,
    PlayerPatch,
    PlayerState,
    PlayerUpdate,
    Ready,
    ResourceReleasedEvent,
    StreamStats,
    SubtitlesFailedEvent,
    TrackEndEvent,
    TrackExceptionEvent,
    TrackRequest,
    TrackStartEvent,
    TrackStuckEvent,
    WebSocketClosedEvent,
)
from strawberry_cord.tracks import (
    Media,
    Picture,
    Playable,
    SlateImages,
    Subtitles,
    describe,
    media_request,
    subtitle_request,
)

logger = get_logger("cord.playback")

type Command = Callable[[], Awaitable[None]]
type Listener = Callable[[bytes], None]


@final
class Controls:
    """Whether it was paused here, and why it failed."""

    def __init__(self) -> None:
        self.paused: bool = False
        self.failure: str | None = None


@final
class Preview:
    """The player's last sent picture, fetched while anybody is looking."""

    def __init__(
        self,
        fetch: Callable[[], Awaitable[bytes | None]],
        enable: Callable[[bool], None],
        interval: float = PREVIEW_POLL_SECONDS,
    ) -> None:
        self.latest: bytes | None = None
        self._fetch = fetch
        self._enable = enable
        self._interval = interval
        self._listeners: list[Listener] = []
        self._poller: asyncio.Task[None] | None = None
        self._closed = False

    @property
    def supported(self) -> bool:
        return True

    @property
    def wanted(self) -> bool:
        return bool(self._listeners)

    def listen(self, listener: Listener) -> Callable[[], None]:
        """Call `listener(jpeg)` for each new picture; returns how to stop."""
        self._listeners.append(listener)
        if self._poller is None and not self._closed:
            self._enable(True)
            self._poller = asyncio.get_running_loop().create_task(self._poll())
        if (latest := self.latest) is not None:
            listener(latest)

        def stop() -> None:
            if listener in self._listeners:
                self._listeners.remove(listener)
            if not self._listeners:
                self._stop_polling()

        return stop

    def close(self) -> None:
        self._closed = True
        self._listeners.clear()
        self._stop_polling(tell=False)

    def _stop_polling(self, *, tell: bool = True) -> None:
        poller, self._poller = self._poller, None
        if poller is None:
            return
        _ = poller.cancel()
        if tell:
            self._enable(False)

    async def _poll(self) -> None:
        while True:
            try:
                picture = await self._fetch()
            except PlayerError as exc:
                logger.debug("no preview from the player: {}", exc)
                picture = None
            if picture is not None and picture != self.latest:
                self.latest = picture
                for listener in list(self._listeners):
                    listener(picture)
            await asyncio.sleep(self._interval)


@final
class Playback:
    """What one Straw Player player plays, and the commands to change it."""

    def __init__(
        self,
        link: PlayerClient,
        guild_id: str,
        source: Playable,
        *,
        codec: CodecName,
        video: bool,
        repeat: bool = True,
        audio: bool | None = None,
        images: SlateImages | None = None,
    ) -> None:
        self.link: PlayerClient = link
        self.guild_id: str = guild_id
        self.controls: Controls = Controls()
        self.lost: asyncio.Event = asyncio.Event()
        """Set when a Discord connection, or the player itself, is gone for good."""
        self.preview: Preview | None = (
            Preview(lambda: link.preview(guild_id), self._want_previews)
            if video
            else None
        )
        self._codec: CodecName = codec
        self._video = video
        self._repeat = repeat
        self._audio = audio
        self._images = images if images is not None else SlateImages()
        self._current: Playable = source
        self._state = _fresh_state(source, _pending_start(source))
        self._received = time.monotonic()
        self._track_id: str | None = None
        self._replacing = False
        """Until the new track starts, the player's state is the old one's."""
        self._stall_slate: Picture | None = None
        self._held: float | None = None
        self._finished = False
        self._on_finished: list[Callable[[], None]] = []
        self._watchers: list[Callable[[], None]] = []
        self._subtitles: Subtitles | None = _own_subtitles(source)
        self._asked_subtitles: Subtitles | None = self._subtitles
        """The ones the player was last told of; others may be waiting to be sent."""
        self._subtitle_watchers: list[Callable[[str], None]] = []
        self._commands: asyncio.Queue[Command] = asyncio.Queue()
        self._busy = 0
        self._tasks: list[asyncio.Task[None]] = []
        self._unsubscribe: Callable[[], None] | None = None
        self._unready: Callable[[], None] | None = None

    # -- lifecycle ---------------------------------------------------------

    async def open(self, connect: PlayerPatch) -> None:
        """Connect the player (`connect`: voice, stream, plan) and play the source."""
        self._unsubscribe = self.link.subscribe(self.guild_id, self._on_message)
        self._unready = self.link.on_ready(self._on_ready)
        request = await self._request_for(self._current, _pending_start(self._current))
        self._track_id = request.id
        player = await self.link.update_player(
            self.guild_id, connect.model_copy(update={"track": request})
        )
        self._apply(player.state)
        loop = asyncio.get_running_loop()
        self._tasks = [
            loop.create_task(self._work(), name="cord-commands"),
            loop.create_task(self._refresh_slates(), name="cord-slates"),
        ]
        logger.info(
            "the player plays {} for guild {}", describe(self._current), self.guild_id
        )

    async def close(self) -> None:
        """Stop following the player (the caller deletes it)."""
        if self.preview is not None:
            self.preview.close()
        for task in self._tasks:
            _ = task.cancel()
        for task in self._tasks:
            with contextlib.suppress(asyncio.CancelledError):
                await task
        self._tasks = []
        for undo in (self._unsubscribe, self._unready):
            if undo is not None:
                undo()
        self._images.close()

    # -- state -------------------------------------------------------------

    @property
    def position(self) -> float:
        """Seconds into the media, moved along since the last update. Frozen while
        paused or stalled."""
        if self._held is not None:
            return self._held
        state = self._state
        position = state.position
        moving = state.started and not (
            state.paused or state.seeking or state.stalled or state.finished
        )
        if moving and not self.controls.paused:
            position += time.monotonic() - self._received
        if state.duration is not None:
            position = min(position, state.duration)
        return max(0.0, position)

    @property
    def started(self) -> bool:
        return self._held is not None or self._state.started

    @property
    def seeking(self) -> bool:
        return self._state.seeking

    @property
    def duration(self) -> float | None:
        return self._state.duration

    @property
    def source(self) -> Playable:
        """The item being played: during a stall, the held one, not the slate."""
        return self._current

    @property
    def seekable(self) -> bool:
        return self._state.seekable

    @property
    def buffered_until(self) -> float | None:
        return self._state.buffered_until

    @property
    def buffer_bytes(self) -> tuple[int, float] | None:
        return self._state.buffer_bytes

    @property
    def buffer_complete(self) -> bool:
        return self._state.buffer_complete

    @property
    def stalled(self) -> bool:
        return self._held is not None

    @property
    def finished(self) -> bool:
        return self._finished

    @property
    def codec(self) -> CodecName:
        """What the stream is encoded as: what the player says, else what was asked."""
        reported = self._state.codec
        return self._codec if reported is None else reported

    @property
    def state(self) -> PlayerState:
        """The player's last word on its state (not moved along)."""
        return self._state

    def watch_started(self, callback: Callable[[], None]) -> Callable[[], None]:
        """Call `callback` whenever `started` or `seeking` flips; returns a stop."""
        self._watchers.append(callback)

        def stop() -> None:
            if callback in self._watchers:
                self._watchers.remove(callback)

        return stop

    @property
    def subtitles(self) -> Subtitles | None:
        """What is drawn into the pictures, as far as the player has not refused it."""
        return self._subtitles

    def watch_subtitles(self, callback: Callable[[str], None]) -> Callable[[], None]:
        """Call `callback(why)` when the subtitles cannot be shown; returns a stop."""
        self._subtitle_watchers.append(callback)

        def stop() -> None:
            if callback in self._subtitle_watchers:
                self._subtitle_watchers.remove(callback)

        return stop

    def stats(self) -> StreamStats | None:
        """What the player last counted for this guild's stream, if it has said."""
        stats = self.link.stats
        streams = stats.streams if stats else ()
        return next((s for s in streams if s.guild_id == self.guild_id), None)

    # -- commands ----------------------------------------------------------

    def pause(self) -> None:
        self.controls.paused = True
        self._freeze()
        self._send(PlayerPatch(paused=True))

    def resume(self) -> None:
        self.controls.paused = False
        self._received = time.monotonic()
        self._send(PlayerPatch(paused=False))

    def play(self, item: Playable, *, start: float | None = None) -> None:
        """Replace what is playing, keeping the stream open."""
        start = _pending_start(item) if start is None else start
        was_stalled = self._held is not None
        self._current, self._held, self._stall_slate = item, None, None
        self._subtitles = _own_subtitles(item)
        self._finished = False
        self._on_finished.clear()
        self.controls.failure = None
        self._set(
            _fresh_state(item, start).model_copy(
                update={"connected": self._state.connected}
            )
        )
        self._track_id = None
        self._replacing = True

        async def play() -> None:
            request = await self._request_for(item, start)
            if self._current is not item:
                return  # replaced before it was sent
            self._track_id = request.id
            patch = (
                PlayerPatch(track=request, stall=None)
                if was_stalled
                else PlayerPatch(track=request)
            )
            try:
                self._apply(await self.link.update_player(self.guild_id, patch))
            except PlayerError as exc:
                if self._current is item:
                    self._fail(f"the player would not play it: {exc}")

        self._queue(play)

    def show_subtitles(self, subtitles: Subtitles | None) -> None:
        """Draw `subtitles` from now on, or none. The item opens again where it is."""
        item = self._current
        if not isinstance(item, Media) or subtitles == self._subtitles:
            return
        self._end_stall_locally()
        self._subtitles = subtitles

        async def show() -> None:
            stale = self._current is not item or self._subtitles is not subtitles
            if stale or self._asked_subtitles is subtitles:
                return
            self._asked_subtitles = subtitles
            request = await asyncio.to_thread(subtitle_request, subtitles)
            patch = PlayerPatch(subtitles=request)
            self._apply(await self.link.update_player(self.guild_id, patch))

        self._queue(show)

    def when_finished(self, callback: Callable[[], None]) -> None:
        """Call `callback` when the item has played to its end; at once if it has."""
        if self._finished:
            callback()
            return
        self._on_finished.append(callback)

    def seek(self, seconds: float) -> float:
        """Jump to `seconds` into the media; returns where it is asked to land."""
        if not self.seekable:
            raise ValueError("this source cannot seek")
        target = self._clamp(seconds)
        self._end_stall_locally()
        self._set(self._state.model_copy(update={"position": target, "seeking": True}))
        self._send(PlayerPatch(position=target))
        return target

    def skip(self, seconds: float) -> float:
        """Seek relative to the present position."""
        if not self.seekable:
            raise ValueError("this source cannot seek")
        target = self._clamp(self.position + seconds)
        self._end_stall_locally()
        self._set(self._state.model_copy(update={"position": target, "seeking": True}))

        async def skip() -> None:
            landed = await self.link.skip(self.guild_id, seconds)
            self._set(self._state.model_copy(update={"position": landed}))

        self._queue(skip)
        return target

    def refresh(self) -> float | None:
        """Re-open the current item where it is; None for one that cannot seek."""
        if not self.seekable:
            return None
        at = self.position
        self._end_stall_locally()

        async def refresh() -> None:
            landed = await self.link.refresh(self.guild_id)
            if landed is not None:
                self._set(self._state.model_copy(update={"position": landed}))

        self._queue(refresh)
        return at

    def stall(self, slate: Picture) -> bool:
        """Show `slate` in place of the item, keeping the item's position."""
        if self._held is not None or not self.seekable or self.buffered_until is None:
            return False
        at = self.position
        self._held, self._stall_slate = at, slate

        async def stall() -> None:
            request = await self._slate_request(slate)
            if self._stall_slate is slate:
                self._apply(
                    await self.link.update_player(
                        self.guild_id, PlayerPatch(stall=request)
                    )
                )

        self._queue(stall)
        logger.info("stalled at {:.1f}s: buffering screen on the stream", at)
        return True

    def unstall(self) -> float | None:
        """Go back to the held item where it stopped; None if it was not stalled."""
        at = self._held
        if at is None:
            return None
        self._end_stall_locally()
        return at

    # -- internals ---------------------------------------------------------

    async def retune(self, plan: PlanPatch) -> None:
        """Change the stream's size, rate or bitrate; done once the player took it."""
        if not self._video:
            raise ValueError("an audio playback has no picture to retune")
        patch = PlayerPatch(plan=plan)
        done: asyncio.Future[None] = asyncio.get_running_loop().create_future()

        async def retune() -> None:
            try:
                self._apply(await self.link.update_player(self.guild_id, patch))
            finally:
                if not done.done():
                    done.set_result(None)

        self._queue(retune)
        await done

    def _end_stall_locally(self) -> None:
        if self._held is None:
            return
        self._set(
            self._state.model_copy(update={"position": self._held, "stalled": False})
        )
        self._held, self._stall_slate = None, None
        self._send(PlayerPatch(stall=None))

    def _clamp(self, seconds: float) -> float:
        duration = self.duration
        if duration is not None:
            seconds = min(seconds, max(0.0, duration - 1.0))
        return max(0.0, seconds)

    def _freeze(self) -> None:
        """Keep the position where it is now (a pause)."""
        self._set(self._state.model_copy(update={"position": self.position}))

    def _want_previews(self, on: bool) -> None:
        self._send(PlayerPatch(preview=on))

    def _send(self, patch: PlayerPatch) -> None:
        async def send() -> None:
            self._apply(await self.link.update_player(self.guild_id, patch))

        self._queue(send)

    def _queue(self, command: Command) -> None:
        self._busy += 1
        self._commands.put_nowait(command)

    async def _work(self) -> None:
        while True:
            command = await self._commands.get()
            try:
                await command()
            except PlayerError as exc:
                logger.warning("a command to the player failed: {}", exc)
            except Exception:
                logger.exception("a command to the player failed")
            finally:
                self._busy -= 1

    async def _request_for(self, item: Playable, start: float) -> TrackRequest:
        if not isinstance(item, Media):
            return await self._slate_request(item)
        audio = True if self._audio is None else self._audio
        self._asked_subtitles = self._subtitles
        item = item.model_copy(update={"subtitles": self._subtitles})
        return await asyncio.to_thread(
            media_request, item, start=start, loop=self._repeat, audio=audio
        )

    async def _slate_request(self, slate: Picture) -> TrackRequest:
        picture = await asyncio.to_thread(slate.render)
        request, _fresh = self._images.request(slate.title, picture)
        return request

    async def _refresh_slates(self) -> None:
        """Send a slate's picture again when what it says changed."""
        while True:
            await asyncio.sleep(SLATE_REFRESH_SECONDS)
            if self._busy == 0 and self._on_wire_slate() is not None:
                self._queue(self._redraw)

    def _on_wire_slate(self) -> Picture | None:
        if self._stall_slate is not None:
            return self._stall_slate
        return None if isinstance(self._current, Media) else self._current

    async def _redraw(self) -> None:
        slate = self._on_wire_slate()
        if slate is None:
            return
        picture = await asyncio.to_thread(slate.render)
        if slate is not self._on_wire_slate():
            return
        request, fresh = self._images.request(slate.title, picture)
        if not fresh:
            return
        if slate is self._stall_slate:
            patch = PlayerPatch(stall=request)
        else:
            self._track_id = request.id
            patch = PlayerPatch(track=request)
        self._apply(await self.link.update_player(self.guild_id, patch))

    def _apply(self, reply: Player | PlayerState | None) -> None:
        """Take the player's word for the state (a command's reply, or an update).
        That a track ended is not taken from it: only its event says which one did."""
        if reply is None or self._replacing:
            return
        state = reply.state if isinstance(reply, Player) else reply
        if not state.started and state.duration is None:
            # not opened by the player yet: what the caller said still holds
            state = state.model_copy(update=_known(self._current))
        self._set(state)

    def _set(self, state: PlayerState) -> None:
        was = (self.started, self.seeking)
        self._state, self._received = state, time.monotonic()
        if (self.started, self.seeking) != was:
            for callback in list(self._watchers):
                callback()

    def _on_message(self, message: GuildMessage) -> None:
        match message:
            case PlayerUpdate(state=state):
                if self._busy == 0:
                    self._apply(state)
            case TrackStartEvent(track=track) if track.id == self._track_id:
                self._replacing = False
            case TrackEndEvent(track=track, reason=reason) if (
                track.id == self._track_id
            ):
                self._replacing = False
                if reason == "loadFailed":
                    self._fail(self.controls.failure or "the player could not load it")
                elif reason == "finished":
                    self._finish()
            case TrackExceptionEvent(track=track, exception=exception) if (
                track.id == self._track_id
            ):
                logger.warning("the player failed on the track: {}", exception.message)
                self.controls.failure = exception.message
            case SubtitlesFailedEvent(track=track, reason=reason) if (
                track.id == self._track_id
            ):
                self._no_subtitles(reason)
            case TrackStuckEvent(threshold_ms=threshold):
                logger.warning("the player has had no media for {} ms", threshold)
            case ConnectionLostEvent(connection=connection):
                self._connection_lost(f"the {connection} connection is gone for good")
            case WebSocketClosedEvent(
                code=code, connection=connection, by_remote=remote
            ):
                logger.info(
                    "the player's {} connection closed ({}, by Discord: {})",
                    connection,
                    code,
                    remote,
                )
            case ResourceReleasedEvent(resource_id=resource):
                self._images.release(resource)
            case (
                KeyframeRequestedEvent()
                | TrackStartEvent()
                | TrackEndEvent()
                | TrackExceptionEvent()
                | SubtitlesFailedEvent()
            ):
                pass

    def _no_subtitles(self, why: str) -> None:
        logger.warning("playing without subtitles: {}", why)
        if self._subtitles is not self._asked_subtitles:
            return  # about some that were replaced since
        self._subtitles = self._asked_subtitles = None
        for callback in list(self._subtitle_watchers):
            callback(why)

    def _on_ready(self, ready: Ready) -> None:
        if not ready.resumed:
            self._connection_lost("the player lost its session (it restarted?)")

    def _connection_lost(self, why: str) -> None:
        logger.error("{}", why)
        self.controls.failure = why
        self.lost.set()

    def _fail(self, why: str) -> None:
        self.controls.failure = why
        self._finish()

    def _finish(self) -> None:
        if self._finished:
            return
        self._finished = True
        told, self._on_finished = self._on_finished, []
        for callback in told:
            callback()


def _pending_start(item: Playable) -> float:
    """Where an item asks to start."""
    return item.start if isinstance(item, Media) else 0.0


def _own_subtitles(item: Playable) -> Subtitles | None:
    return item.subtitles if isinstance(item, Media) else None


def _known(item: Playable) -> dict[str, float | bool | None]:
    """What the caller knows of an item before the player reports on it."""
    if isinstance(item, Media):
        return {"duration": item.duration, "seekable": item.seekable}
    return {"duration": None, "seekable": False}


def _fresh_state(item: Playable, start: float) -> PlayerState:
    """What is known of an item before the player reports on it."""
    return PlayerState.model_validate(
        {
            "position": start,
            "buffer_complete": not isinstance(item, Media),
            **_known(item),
        }
    )
