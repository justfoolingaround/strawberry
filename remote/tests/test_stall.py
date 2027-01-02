"""A stall puts a slate on the wire and keeps the item's buffer behind it."""

from __future__ import annotations

import asyncio
import contextlib

import pytest

from strawberry_remote.core.media.source import PlainSource

from .support.media_session import PLAN, slate_playback, until

pytestmark = pytest.mark.usefixtures("fast_time")


@contextlib.asynccontextmanager
async def playing(fake, clip):
    """The clip playing on a stream that began on a slate."""
    async with slate_playback(fake) as (conn, slate, playback):
        await until(lambda: playback.started, "the slate to start")
        item = PlainSource(str(clip))
        _ = item.configure(conn.video_codec, plan=PLAN)
        playback.play_source(item)
        await until(lambda: playback.position > 0.4, "the clip to play")
        yield playback, item, slate


async def test_a_stall_keeps_the_buffer_and_resumes_near_where_it_stopped(fake, clip):
    async with playing(fake, clip) as (playback, item, slate):
        finished: list[bool] = []
        playback.when_finished(lambda: finished.append(True))

        assert playback.stall(slate)
        assert not playback.stall(slate), "a second stall while stalled is refused"
        at = playback.position
        await asyncio.sleep(0.3)

        assert playback.stalled and playback.started
        assert playback.position == at, "the position holds while stalled"
        assert playback.source is item
        assert item.buffered_until is not None, "the buffer must survive the slate"

        landed = playback.unstall()

        assert landed is not None and abs(landed - at) <= 1.5
        assert not playback.stalled
        assert playback.unstall() is None, "nothing left to resume"
        await until(lambda: bool(finished), "the clip to finish after the stall")


async def test_a_seek_during_a_stall_ends_it(fake, clip):
    async with playing(fake, clip) as (playback, item, slate):
        assert playback.stall(slate)
        await asyncio.sleep(0.1)
        target = playback.seek(0.5)
        assert not playback.stalled
        assert playback.source is item
        assert abs(target - 0.5) <= 1.5


async def test_without_a_stall_switching_to_a_slate_loses_the_buffer(fake, clip):
    async with playing(fake, clip) as (playback, item, slate):
        assert item.buffered_until is not None
        playback.play_source(slate)
        await until(lambda: item.buffered_until is None, "the buffer to be dropped")


async def test_discarding_a_stalled_item_closes_its_pipeline(fake, clip):
    async with playing(fake, clip) as (playback, item, slate):
        assert playback.stall(slate)
        await asyncio.sleep(0.2)
        assert item.buffered_until is not None
        playback.play_source(slate)
        item.discard()
        await until(lambda: item.buffered_until is None, "the pipeline to close")


async def test_a_held_item_that_reached_its_end_says_nothing_more_will_come(fake, clip):
    """What the buffering screen waits on must see the end behind the slate."""
    async with playing(fake, clip) as (playback, item, slate):
        assert playback.stall(slate)
        await until(item.buffer_complete, "the end of the held item")
        assert playback.buffer_complete
        assert slate.buffer_complete(), "a slate never has anything to wait for"


async def test_redrawing_during_a_stall_starts_again_where_the_item_stopped(fake, clip):
    """The bug this catches: a subtitle change on the buffering screen ended the
    stall first, then read the position: the slate's, not the item's."""
    async with playing(fake, clip) as (playback, item, slate):
        await until(lambda: playback.position > 1.5, "the clip to play on")
        assert playback.stall(slate)
        at = playback.position
        await asyncio.sleep(0.3)
        landed = playback.refresh()
        assert landed is not None and abs(landed - at) <= 0.1, (landed, at)
        assert playback.source is item
