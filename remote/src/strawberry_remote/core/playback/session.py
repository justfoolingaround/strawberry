"""Wiring: announce the stream, build the tracks, run them, tear them down."""

import asyncio
import contextlib
import threading
import time
from collections.abc import AsyncGenerator, Awaitable, Callable
from dataclasses import dataclass, field
from typing import Annotated, NamedTuple

from strawberry_remote.common.logs import get_logger
from strawberry_remote.core.media.codecs.specs import VideoCodec
from strawberry_remote.core.media.source.source import Source
from strawberry_remote.core.media.source.types import MediaSource, StreamPlan
from strawberry_remote.core.playback.clock.controls import PlaybackControls
from strawberry_remote.core.playback.clock.timeline import MediaGate, Timeline
from strawberry_remote.core.playback.constants import (
    AUDIO_INTERVAL,
    STOPPED_EPOCH,
    THREAD_JOIN_SECONDS,
)
from strawberry_remote.core.playback.preview import Preview
from strawberry_remote.core.playback.sinks import (
    AccessUnitSink,
    AudioSink,
    FrameSink,
    SendConnection,
)
from strawberry_remote.core.playback.switch import SourceSwitch
from strawberry_remote.core.playback.track import Track
from strawberry_remote.core.transport.constants import ANNOUNCED_MAX_BITRATE
from strawberry_remote.core.transport.state import ConnectionSnapshot

logger = get_logger("streamer")


class NothingToSend(ValueError):
    """A playback would have no track: nothing could ever end it."""


class PlaybackStats(NamedTuple):
    slips: int
    dropped_video: int
    dropped_audio: int
    runs: int
    connection: ConnectionSnapshot | None


@dataclass(slots=True)
class _Held:
    """The item whose buffer is kept while a slate is on the wire."""

    source: MediaSource | None = None
    at: Annotated[float, "seconds into the item when it stalled"] = 0.0
    since: float = 0.0


@dataclass(frozen=True, slots=True)
class Playback:
    """A running playback: its shared clock, its controls and its threads."""

    switch: SourceSwitch
    timeline: Timeline
    controls: PlaybackControls
    threads: list[threading.Thread]
    preview: Annotated[
        Preview | None, "a look at the video being sent; None without video"
    ] = None
    codec: Annotated[
        VideoCodec | None,
        "what the stream is encoded as, for configuring a source to play on it",
    ] = None
    retune: Annotated[
        Callable[[StreamPlan], Awaitable[None]] | None,
        "change what the open stream announces (size, rate) without reopening it",
    ] = None

    link: Annotated[
        Callable[[], ConnectionSnapshot] | None,
        "the media connection's counters",
    ] = None
    lost: Annotated[
        asyncio.Event | None,
        "set when the media connection is gone for good (it could not resume)",
    ] = None

    held: _Held = field(default_factory=_Held, init=False, repr=False)

    def stats(self) -> PlaybackStats:
        """What has been dropped, slipped and sent so far."""
        item = self.source
        dropped = item.drops() if isinstance(item, Source) else (0, 0)
        return PlaybackStats(
            slips=self.timeline.slips,
            dropped_video=dropped[0],
            dropped_audio=dropped[1],
            runs=self.timeline.runs,
            connection=self.link() if self.link is not None else None,
        )

    def pause(self) -> None:
        self.controls.pause()

    def resume(self) -> None:
        self.controls.resume()

    @property
    def position(self) -> float:
        """Seconds into the media. Frozen while paused or stalled."""
        if self.held.source is not None:
            return self.held.at
        return self.timeline.position()

    @property
    def started(self) -> bool:
        """Frames are flowing (a stall's slate counts)."""
        return self.held.source is not None or self.timeline.started

    @property
    def seeking(self) -> bool:
        """Not flowing, but it has been: waiting on a seek rather than a start."""
        return not self.timeline.started and self.timeline.runs > 0

    @property
    def duration(self) -> float | None:
        return self.source.duration

    @property
    def source(self) -> MediaSource:
        """The item being played: during a stall, the held one, not the slate."""
        return self.held.source or self.switch.current

    @property
    def seekable(self) -> bool:
        return self.source.seekable

    @property
    def buffered_until(self) -> float | None:
        """How far into the media what is ready to send reaches, or None for a
        source that does not read ahead (live, or the slate)."""
        return self.source.buffered_until

    @property
    def buffer_bytes(self) -> tuple[int, float] | None:
        """Bytes made and waiting, and the rate they are being made at, or None
        for a source that does not read ahead."""
        return self.source.buffer_bytes()

    @property
    def buffer_complete(self) -> bool:
        """Nothing more will come into the buffer without reading it: waiting
        for more would be waiting forever."""
        return self.source.buffer_complete()

    @property
    def stalled(self) -> bool:
        return self.held.source is not None

    def stall(self, slate: MediaSource) -> bool:
        """Put `slate` on the wire and keep the item's buffer filling behind it."""
        item = self.switch.current
        if self.stalled or not item.seekable or item.buffered_until is None:
            return False
        at = self.timeline.position()
        item.hold()
        self.held.source, self.held.at, self.held.since = item, at, time.monotonic()
        _ = self.switch.switch(slate)
        self.timeline.expect(0.0)
        self.controls.restart()
        logger.info("stalled at {:.1f}s: buffering screen on the stream", at)
        return True

    def unstall(self) -> float | None:
        """Go back to the held item at the nearest key frame in its buffer, or
        reopen it where it stopped if the buffer is gone. Where it landed."""
        item = self.held.source
        if item is None:
            return None
        at, waited = self.held.at, time.monotonic() - self.held.since
        landed = item.seek_buffered(at)
        reopened = landed is None
        target = item.seek(at) if landed is None else landed
        self._end_stall()
        self.timeline.expect(target)
        self.controls.restart()
        logger.info(
            "resumed at {:.1f}s after {:.1f}s stalled at {:.1f}s ({})",
            target,
            waited,
            at,
            "buffer was gone: reopened" if reopened else "from the buffer",
        )
        return target

    def _end_stall(self) -> None:
        item = self.held.source
        if item is None:
            return
        item.unhold()
        _ = self.switch.switch(item)
        self.held.source = None

    def play_source(self, source: MediaSource, *, start: float = 0.0) -> None:
        """Replace what is playing, keeping the stream open."""
        self._end_stall()
        _ = self.switch.switch(source)
        self.controls.forget_finish_callbacks()
        self.timeline.expect(start)
        self.controls.restart()

    @property
    def finished(self) -> bool:
        """The source played to its end and was not asked to repeat."""
        return self.controls.finished

    def when_finished(self, callback: Callable[[], None]) -> None:
        """Call `callback` from a sender thread when `finished`."""
        self.controls.when_finished(callback)

    def seek(self, seconds: float) -> float:
        """Jump to `seconds` into the media; returns where it landed."""
        self._end_stall()
        if not self.source.seekable:
            raise ValueError("this source cannot seek")
        landed = self.source.seek_buffered(seconds)
        target = landed if landed is not None else self.source.seek(seconds)
        self.timeline.expect(target)
        self.controls.restart()
        return target

    def refresh(self) -> float | None:
        """Make what is buffered ahead again from here, as how it is drawn changed (a
        subtitle track); None where nothing is read ahead, as it applies at once."""
        if not self.source.seekable or self.source.buffered_until is None:
            return None
        at = self.position  # while stalled, ending it would give the slate's
        self._end_stall()
        target = self.source.seek(at)
        self.timeline.expect(target)
        self.controls.restart()
        return target

    def skip(self, seconds: float) -> float:
        """Seek relative to the present position."""
        return self.seek(max(0.0, self.position + seconds))


def _start(
    conn: SendConnection,
    source: MediaSource,
    *,
    video_fps: float | None,
    pause_event: threading.Event | None,
    repeat: bool = True,
    audio: bool | None = None,
    lost: asyncio.Event | None = None,
) -> tuple[Playback, list[Track[bytes] | Track[list[bytes]]]]:
    """The clock, the controls and the tracks. Nothing runs yet."""
    timeline = Timeline()
    controls = PlaybackControls(timeline, pause_event)
    controls.repeat = repeat
    conn.bind_clock(timeline.now)

    with_audio = source.has_audio if audio is None else audio
    switch = SourceSwitch(source, lambda: controls.running <= 1)
    parties = (1 if video_fps is not None else 0) + (1 if with_audio else 0)
    if parties == 0:
        raise NothingToSend("the source has no sound, and no picture is sent")
    gate = MediaGate(parties, on_release=timeline.begin_run)
    controls.on_restart(gate.restart)
    controls.on_stop(lambda: gate.restart(STOPPED_EPOCH))
    controls.on_restart(lambda _epoch: timeline.forget_offers())

    tracks: list[Track[bytes] | Track[list[bytes]]] = []
    if video_fps is not None:
        if conn.video_codec.nal is not None:
            tracks.append(
                Track(
                    switch,
                    AccessUnitSink(conn),
                    timeline,
                    controls,
                    interval=1 / video_fps,
                    gate=gate,
                )
            )
        else:
            tracks.append(
                Track(
                    switch,
                    FrameSink(conn),
                    timeline,
                    controls,
                    interval=1 / video_fps,
                    gate=gate,
                )
            )
    if with_audio:
        tracks.append(
            Track(
                switch,
                AudioSink(conn),
                timeline,
                controls,
                interval=AUDIO_INTERVAL,
                gate=gate,
            )
        )
    controls.expect_tracks(len(tracks))
    preview: Preview | None = None
    if video_fps is not None:
        preview = Preview(conn.video_codec)
        switch.tap = preview.offer

    async def retune(plan: StreamPlan) -> None:
        await announce_plan(conn, plan)
        if video_fps is not None:
            tracks[0].interval = 1 / plan.fps

    playback = Playback(
        switch,
        timeline,
        controls,
        [],
        preview,
        conn.video_codec,
        retune,
        link=conn.snapshot,
        lost=lost,
    )
    return playback, tracks


async def announce_plan(conn: SendConnection, plan: StreamPlan) -> None:
    """Tell Discord what the stream is now: size, rate, and the pacing to match."""
    conn.video_sender.fps = plan.fps
    _ = await conn.set_video_state(
        True, plan.width, plan.height, plan.fps, bitrate=ANNOUNCED_MAX_BITRATE
    )
    conn.set_video_bitrate(plan.bitrate_max)
    conn.video_frame_interval = 1 / plan.fps


@contextlib.asynccontextmanager
async def _run(
    conn: SendConnection,
    source: MediaSource,
    *,
    video_fps: float | None,
    pause_event: threading.Event | None,
    repeat: bool = True,
    audio: bool | None = None,
    lost: asyncio.Event | None = None,
) -> AsyncGenerator[Playback]:
    playback, tracks = _start(
        conn,
        source,
        video_fps=video_fps,
        pause_event=pause_event,
        repeat=repeat,
        audio=audio,
        lost=lost,
    )
    playback.threads.extend(track.spawn() for track in tracks)
    try:
        yield playback
    finally:
        playback.controls.stop()
        if playback.preview is not None:
            playback.preview.close()
        # Off the event loop: a sender inside a slow read must not freeze it.
        await asyncio.to_thread(_join, playback.threads)


def _join(threads: list[threading.Thread]) -> None:
    deadline = time.monotonic() + THREAD_JOIN_SECONDS
    for thread in threads:
        thread.join(timeout=max(0.0, deadline - time.monotonic()))
    stuck = [thread.name for thread in threads if thread.is_alive()]
    if stuck:
        logger.warning(
            "sender(s) {} still running {:.0f}s after the stop; left behind",
            ", ".join(stuck),
            THREAD_JOIN_SECONDS,
        )


@contextlib.asynccontextmanager
async def play_voice(
    conn: SendConnection,
    source: MediaSource,
    *,
    pause_event: threading.Event | None = None,
    repeat: bool = True,
) -> AsyncGenerator[Playback]:
    """Send `source`'s audio to the voice channel."""
    await conn.wait_dave_ready()
    _ = await conn.set_speaking(True)
    async with _run(
        conn, source, video_fps=None, pause_event=pause_event, repeat=repeat
    ) as pb:
        yield pb


@contextlib.asynccontextmanager
async def play(
    conn: SendConnection,
    source: MediaSource,
    *,
    pause_event: threading.Event | None = None,
    repeat: bool = True,
    audio: bool | None = None,
    lost: asyncio.Event | None = None,
) -> AsyncGenerator[Playback]:
    """Send `source` on `conn` until the context is exited; `lost` is the
    connection's "gone for good" event, for the player to watch."""
    await conn.wait_dave_ready()

    plan = source.plan()
    logger.info(
        "streaming video {}x{} @ {}fps to ssrc {}, {} bps encoding, {} announced"
        + " (dave ready: {})",
        plan.width,
        plan.height,
        plan.fps,
        conn.video_ssrc,
        f"{plan.bitrate:,}",
        f"{ANNOUNCED_MAX_BITRATE:,}",
        conn.dave_manager.ready,
    )
    _ = await conn.set_speaking(True)
    await announce_plan(conn, plan)

    logger.info("media source: PyAV (in-process)")
    async with _run(
        conn,
        source,
        video_fps=plan.fps,
        pause_event=pause_event,
        repeat=repeat,
        audio=audio,
        lost=lost,
    ) as pb:
        yield pb
