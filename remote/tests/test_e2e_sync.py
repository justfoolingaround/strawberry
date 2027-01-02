"""Lip sync, judged by a viewer: a flash and a beep made together arrive together.

The clip flashes white for one frame and starts a beep on every whole second of
its own clock. It is streamed through the real client to the fake Discord, the
viewer decodes what it received, and each flash is matched with the nearest
beep: the gap between their arrivals is what a person watching would see.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from strawberry_cord_testing.fake_discord import FakeDiscord
from strawberry_cord_testing.media import SYNC_MARKS, make_clip, make_sync_clip
from strawberry_cord_testing.sync import (
    LIP_SYNC_SECONDS,
    WATCHED_SECONDS,
    beeps,
    flashes,
    gaps,
)

from strawberry_remote.core.media.source import PlainSource
from strawberry_remote.core.media.source.resolved import ResolvedSource
from strawberry_remote.core.playback import play as stream
from strawberry_remote.core.signaling.gateway import DiscordGateway

from .support.client import joined_channel
from .support.sync import resolved_apart


async def watched(
    source: PlainSource | ResolvedSource,
    before: PlainSource | None = None,
    marks: int = len(SYNC_MARKS),
) -> list[float]:
    """Stream `source` (after `before`, switched to as the app does) and return
    the flash-to-beep gaps the viewer saw."""
    with pytest.MonkeyPatch.context() as patch:
        async with FakeDiscord() as fake:
            patch.setattr(DiscordGateway, "DISCORD_API_ENDPOINT", fake.api_endpoint)
            async with joined_channel(fake) as joined:
                conn = await joined.gateway.create_stream(
                    joined.session,
                    joined.voice,
                    preferred_region="fake-region",
                    video_codec="H264",
                    video_extension=True,
                )
                try:
                    first = before or source
                    for each in {id(first): first, id(source): source}.values():
                        _ = each.configure(conn.video_codec)
                    async with stream(
                        conn, first, repeat=before is not None
                    ) as playing:
                        session = await fake.wait_for_session("stream")
                        skip_v = skip_a = 0
                        if before is not None:
                            await asyncio.sleep(1.5)
                            skip_v = len(session.video_frames())
                            skip_a = len(session.audio_frames())
                            playing.play_source(source)
                        await asyncio.sleep(WATCHED_SECONDS)
                        video = session.video_frames()[skip_v:]
                        audio = session.audio_frames()[skip_a:]
                finally:
                    await conn.close()
    return gaps(flashes(video), beeps(audio), marks)


async def test_a_flash_and_its_beep_arrive_together(tmp_path: Path):
    clip = make_sync_clip(tmp_path / "sync.mp4")
    seen = await watched(PlainSource(str(clip)))
    assert all(abs(g) < LIP_SYNC_SECONDS for g in seen), seen


async def test_sound_that_starts_later_than_the_picture_stays_in_step(tmp_path: Path):
    clip = make_sync_clip(tmp_path / "late.mp4", audio_from=1.0)
    seen = await watched(PlainSource(str(clip)))
    assert all(abs(g) < LIP_SYNC_SECONDS for g in seen), (
        f"{seen}: both streams run on the file's clock, not each on its own"
    )


async def test_picture_and_sound_from_separate_files_stay_in_step(tmp_path: Path):
    video = make_sync_clip(tmp_path / "video.mp4", audio=False)
    audio = make_sync_clip(tmp_path / "audio.m4a", video=False, audio_from=1.0)
    seen = await asyncio.to_thread(resolved_apart, video, audio)
    gaps_seen = await watched(seen)
    assert all(abs(g) < LIP_SYNC_SECONDS for g in gaps_seen), (
        f"{gaps_seen}: a lookup's two halves share one clock"
    )


async def test_switching_to_an_item_keeps_it_in_step(tmp_path: Path):
    clip = make_sync_clip(tmp_path / "sync.mp4")
    before = PlainSource(str(make_clip(tmp_path / "before.mp4")))
    seen = await watched(PlainSource(str(clip)), before)
    assert all(abs(g) < LIP_SYNC_SECONDS for g in seen), seen


async def test_starting_part_way_into_separate_files_lands_on_the_same_moment(
    tmp_path: Path,
):
    video = make_sync_clip(tmp_path / "video.mp4", audio=False)
    audio = make_sync_clip(tmp_path / "audio.m4a", video=False, audio_from=1.0)
    source = await asyncio.to_thread(resolved_apart, video, audio)
    _ = source.seek(2.0)
    later = [m for m in SYNC_MARKS if m > 2.0]
    seen = await watched(source, marks=len(later))
    assert all(abs(g) < LIP_SYNC_SECONDS for g in seen), (
        f"{seen}: two seconds in is the same moment for picture and sound"
    )
