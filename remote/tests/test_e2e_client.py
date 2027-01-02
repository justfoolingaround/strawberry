"""The public client API, end to end against the fake Discord."""

from __future__ import annotations

import asyncio

import pytest

from strawberry_remote.core.facade import Strawberry

pytestmark = pytest.mark.usefixtures("fast_time")


async def finished(task: asyncio.Task[None], seconds: float = 40) -> None:
    await asyncio.wait_for(task, seconds)


async def test_go_live_runs_for_its_duration(fake, clip):
    async with Strawberry(fake.token) as client:
        voice = await client.join(fake.channel_id, fake.guild_id, region="fake-region")
        task = asyncio.create_task(voice.go_live(str(clip), codec="H264", duration=4))
        session = await fake.wait_for_session("stream")
        await fake.wait_for(lambda: len(session.video_frames()) >= 10, what="frames")
        await finished(task)
    assert session.undecryptable == 0


async def test_play_sends_audio_only(fake, clip):
    async with Strawberry(fake.token) as client:
        voice = await client.join(fake.channel_id, fake.guild_id)
        task = asyncio.create_task(voice.play(str(clip), duration=3))
        session = await fake.wait_for_session("voice")
        await fake.wait_for(lambda: len(session.audio_frames()) >= 10, what="audio")
        await finished(task)
    assert not session.video_frames()


async def test_a_missing_guild_and_region_are_looked_up(fake):
    async with Strawberry(fake.token) as client:
        voice = await client.join(fake.channel_id)
        assert voice.region is not None
        assert voice.voice.state.channel_id == fake.channel_id
        assert voice.voice.state.guild_id == fake.guild_id


async def test_using_the_client_outside_its_context_is_an_error():
    client = Strawberry("x.y.z")
    with pytest.raises(RuntimeError):
        _ = client.gateway
