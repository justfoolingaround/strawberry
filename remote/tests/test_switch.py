"""One stream, many sources: the slate between items, nothing torn down."""

from __future__ import annotations

import asyncio
import itertools
import time

import pytest

from strawberry_remote.core.media.rtp import sender as snd
from strawberry_remote.core.media.source import PlainSource
from strawberry_remote.core.media.source.source import VideoPlan
from strawberry_remote.core.playback import sinks

from .support.media_session import PLAN, slate_playback, until

pytestmark = pytest.mark.usefixtures("fast_time")

AUDIO_CLOCK_RATE = 48000
AUDIO_FRAME_TICKS = 960


async def test_the_stream_stays_open_across_items(fake, clip):
    async with slate_playback(fake) as (conn, slate, playback):
        await until(lambda: playback.started, "the slate to start")
        ssrc = conn.video_ssrc
        item = PlainSource(str(clip))
        _ = item.configure(conn.video_codec, plan=PLAN)
        playback.play_source(item)
        await until(lambda: playback.finished, "the clip to finish")
        playback.play_source(slate)
        await until(lambda: playback.started, "the slate to return")
        assert not playback.finished
        assert conn.video_ssrc == ssrc


async def test_a_swap_while_the_tracks_are_still_starting_loses_neither(
    fake, clip, monkeypatch
):
    """The item is swapped in before the slate's first frame exists, so one
    track is parked at the start gate with the old source. It must not pair
    with the new source's first frame and leave the other track waiting alone
    (audio then started ten seconds late, or not at all)."""
    first: list[float] = []
    orig = sinks.AudioSink.send

    def spy(self, payload, pts=None, *args, **kwargs):
        if len(payload) > 10 and not first:
            first.append(time.monotonic())
        return orig(self, payload, pts, *args, **kwargs)

    monkeypatch.setattr(sinks.AudioSink, "send", spy)
    big = VideoPlan(1280, 720, 30, 3_500_000, 4_900_000)
    async with slate_playback(fake, big) as (conn, _slate, playback):
        item = PlainSource(str(clip))
        _ = item.configure(conn.video_codec, plan=big)
        started = time.monotonic()
        playback.play_source(item)
        await until(lambda: first, "real audio", timeout=6)
        assert first[0] - started < 3


async def test_audio_timestamps_stay_on_the_clock_across_a_swap(
    fake, clip, monkeypatch
):
    stamps: list[int] = []
    orig = snd.RtpSender.send

    def spy(self, sink, frame, pts=None):
        result = orig(self, sink, frame, pts)
        if self.stream.clock_rate == AUDIO_CLOCK_RATE:
            stamps.append(self.stream.timestamp)
        return result

    monkeypatch.setattr(snd.RtpSender, "send", spy)
    async with slate_playback(fake) as (conn, _slate, playback):
        await asyncio.sleep(0.3)
        item = PlainSource(str(clip))
        _ = item.configure(conn.video_codec, plan=PLAN)
        playback.play_source(item)
        await asyncio.sleep(0.5)
    steps = [(b - a) % 2**32 for a, b in itertools.pairwise(stamps)]
    assert all(0 < s < AUDIO_CLOCK_RATE // 4 for s in steps), [
        s for s in steps if not 0 < s < AUDIO_CLOCK_RATE // 4
    ]
    assert steps.count(AUDIO_FRAME_TICKS) > len(steps) * 0.9
