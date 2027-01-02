"""Skip and stop reach a sender wherever it waits.

A sender waiting on a stalled source (a torrent without peers, a server holding
the connection) sat in the buffer until the source sent something or the
network deadline (90 s) failed it; one waiting for a timestamp that jumped an
hour ahead slept the hour. Skip and stop must reach both, and a stop must not
freeze the event loop while it waits for a sender that cannot be reached.
"""

from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import Iterator
from typing import cast

import pytest

from strawberry_remote.core.media.frames import Timed
from strawberry_remote.core.media.source.buffer import FrameBuffer
from strawberry_remote.core.media.source.types import MediaSource
from strawberry_remote.core.playback import PlaybackControls, Timeline, Track
from strawberry_remote.core.playback.switch import SourceSwitch

from .support.media_session import slate_playback, until
from .test_playback import _Recorder

LET_GO_SECONDS = 1.0
"""Far under the network deadline, far over the 0.25 s a buffer waits between looks."""


class _Starved:
    """A source whose buffer never fills: a stalled download."""

    def __init__(self) -> None:
        self.buffer: FrameBuffer[bytes] = FrameBuffer(rate=50, ahead=1.0)
        self.opened = 0
        self.released = threading.Event()

    def reader(self, media: str) -> tuple[object, object]:
        self.opened += 1
        return self, self

    def release(self, current: object) -> None:
        self.released.set()

    def iter_timed(self) -> Iterator[Timed[bytes]]:
        return self.buffer.iter_timed()


class _Jumping:
    """One packet now, the next an hour later: a broken stream's timestamps."""

    seekable = True

    def __init__(self) -> None:
        self.opened = 0

    def reader(self, media: str) -> tuple[object, object]:
        self.opened += 1
        return self, self

    def release(self, current: object) -> None:
        pass

    def iter_timed(self) -> Iterator[Timed[bytes]]:
        yield Timed(0.0, b"now")
        yield Timed(3600.0, b"an hour on")


def _sender(source: object) -> tuple[PlaybackControls, _Recorder, threading.Thread]:
    timeline = Timeline()
    controls = PlaybackControls(timeline)
    controls.expect_tracks(1)
    sink = _Recorder("audio", controls, limit=1000)
    track = Track(cast("SourceSwitch", source), sink, timeline, controls, interval=0.02)
    return controls, sink, track.spawn()


@pytest.mark.parametrize("how", ["skip", "stop"])
def test_a_sender_waiting_on_a_stalled_source_lets_go_when_told(how: str) -> None:
    source = _Starved()
    controls, _, thread = _sender(source)
    time.sleep(0.4)
    assert source.opened == 1 and not source.released.is_set()
    if how == "skip":
        controls.restart()
    else:
        controls.stop()
    assert source.released.wait(LET_GO_SECONDS), "still waiting on the stalled buffer"
    if how == "skip":
        deadline = time.monotonic() + LET_GO_SECONDS
        while source.opened < 2 and time.monotonic() < deadline:
            time.sleep(0.02)
        assert source.opened == 2, "the skip did not open the source again"
    controls.stop()
    thread.join(LET_GO_SECONDS)
    assert not thread.is_alive()


@pytest.mark.parametrize("how", ["skip", "stop"])
def test_a_sender_waiting_for_a_far_timestamp_lets_go_when_told(how: str) -> None:
    source = _Jumping()
    controls, sink, thread = _sender(source)
    deadline = time.monotonic() + LET_GO_SECONDS
    while not sink.sent and time.monotonic() < deadline:
        time.sleep(0.02)
    assert len(sink.sent) == 1
    if how == "skip":
        controls.restart()
        deadline = time.monotonic() + LET_GO_SECONDS
        while len(sink.sent) < 2 and time.monotonic() < deadline:
            time.sleep(0.02)
        assert source.opened == 2 and len(sink.sent) == 2, "still asleep"
    controls.stop()
    thread.join(LET_GO_SECONDS)
    assert not thread.is_alive(), "still asleep"
    assert [pts for _, pts in sink.sent] == [0.0] * len(sink.sent)


class _Stuck:
    """A source whose read never returns and cannot be told to (a native call)."""

    seekable = False
    has_audio = False

    def __init__(self) -> None:
        self.inside = threading.Event()
        self.free = threading.Event()

    def reader(self, media: str) -> tuple[object, object]:
        return self, self

    def release(self, current: object) -> None:
        pass

    def iter_timed(self) -> Iterator[Timed[bytes]]:
        self.inside.set()
        _ = self.free.wait(30)
        yield from ()


async def test_a_stop_does_not_freeze_the_event_loop_on_a_stuck_sender(fake) -> None:
    """The senders were joined on the event loop: each stuck one froze it for
    the two seconds the join waits."""
    stuck = _Stuck()
    ticks = 0

    async def tick() -> None:
        nonlocal ticks
        while True:
            await asyncio.sleep(0.05)
            ticks += 1

    try:
        async with slate_playback(fake) as (_, _, playback):
            playback.play_source(cast("MediaSource", stuck))
            await until(stuck.inside.is_set, "the sender inside the stuck read")
            ticker = asyncio.create_task(tick())
            before = time.monotonic()
        waited = time.monotonic() - before
        _ = ticker.cancel()
        assert waited >= 1.5, "the stop did not wait for the stuck sender"
        assert ticks >= waited / 0.05 / 2, f"{ticks} ticks in {waited:.1f}s"
    finally:
        stuck.free.set()


class _SilentAudio:
    """Video at once, audio never: the video sender waits at the first-frame gate."""

    seekable = False
    has_audio = True

    def __init__(self) -> None:
        self.audio = _Starved()
        self.video_sent = threading.Event()

    def reader(self, media: str) -> tuple[object, object]:
        return (self, self) if media == "video" else self.audio.reader(media)

    def release(self, current: object) -> None:
        pass

    def iter_timed(self) -> Iterator[Timed[bytes]]:
        self.video_sent.set()
        yield Timed(0.0, b"\x00\x00\x00\x01\x65")
        yield from ()


async def test_a_stop_reaches_a_sender_waiting_at_the_first_frame_gate(fake) -> None:
    """The gate waited its ten seconds for the other sender through a stop."""
    source = _SilentAudio()
    async with slate_playback(fake) as (_, _, playback):
        playback.play_source(cast("MediaSource", source))
        await until(source.video_sent.is_set, "the video sender at the gate")
        await asyncio.sleep(0.3)
        threads = list(playback.threads)
        before = time.monotonic()
    assert not any(thread.is_alive() for thread in threads)
    assert time.monotonic() - before < 1.5


class _TwoFrames:
    seekable = True

    def reader(self, media: str) -> tuple[object, object]:
        return self, self

    def release(self, current: object) -> None:
        pass

    def iter_timed(self) -> Iterator[Timed[bytes]]:
        yield Timed(0.0, b"first")
        yield Timed(0.5, b"second")


def test_nothing_is_sent_after_a_stop_that_came_during_the_wait(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A stop while a sender slept toward a frame's moment still sent the frame."""
    from strawberry_remote.core.playback import track as track_module

    monkeypatch.setattr(track_module, "WATCHED_SLEEP_SECONDS", 10.0)
    controls, sink, thread = _sender(_TwoFrames())
    deadline = time.monotonic() + LET_GO_SECONDS
    while not sink.sent and time.monotonic() < deadline:
        time.sleep(0.01)
    controls.stop()
    thread.join(LET_GO_SECONDS)
    assert not thread.is_alive() and len(sink.sent) == 1
