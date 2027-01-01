"""Lip sync, judged by a viewer: a flash and a beep made together arrive together.

The clip flashes white for one frame and starts a beep on every whole second of
its own clock. It is streamed through the real client to the fake Discord, the
viewer decodes what it received, and each flash is matched with the nearest
beep: the gap between their arrivals is what a person watching would see.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import av
import numpy as np
import pytest

from strawberry.core.media.source import PlainSource
from strawberry.core.media.source.resolved import Located, ResolvedSource
from strawberry.core.playback import play as stream
from strawberry.core.signaling.gateway import DiscordGateway

from .support.client import joined_channel
from .support.fake_discord import FakeDiscord, ReceivedFrame
from .support.media import SYNC_MARKS, make_clip, make_sync_clip

LIP_SYNC_SECONDS = 0.08
"""How far apart a flash and its beep may arrive: two frames at 30 fps, about
where people start to notice sound and picture drifting apart."""

IDR_NAL_TYPE = 5
"""The H.264 slice type a decoder can start from."""

WATCHED_SECONDS = 4.5
"""How long the viewer watches: every flash and beep of the clip."""


def _starts_a_picture(data: bytes) -> bool:
    """Whether an H.264 access unit holds a key frame (an IDR slice)."""
    return any(
        data[at + 3] & 0x1F == IDR_NAL_TYPE
        for at in range(len(data) - 3)
        if data[at : at + 3] == b"\x00\x00\x01"
    )


def flashes(frames: list[ReceivedFrame]) -> list[float]:
    """When the white frames arrived. A viewer starts at a key frame: what came
    before it (the last of the previous item, still on the wire) is skipped."""
    decoder = av.CodecContext.create("h264", "r")
    found: list[float] = []
    first = next((i for i, f in enumerate(frames) if _starts_a_picture(f.data)), 0)
    for frame in frames[first:]:
        for picture in decoder.decode(av.Packet(frame.data)):
            if picture.to_ndarray(format="gray").mean() > 128:
                found.append(frame.arrived)
    return found


def beeps(frames: list[ReceivedFrame]) -> list[float]:
    """When each beep began to arrive."""
    decoder = av.CodecContext.create("opus", "r")
    decoder.sample_rate, decoder.layout = 48000, "stereo"
    found: list[float] = []
    loud = False
    for frame in frames:
        for sound in decoder.decode(av.Packet(frame.data)):
            level = float(np.sqrt((sound.to_ndarray().astype(np.float32) ** 2).mean()))
            if level > 0.05 and not loud:
                found.append(frame.arrived)
            loud = level > 0.05
    return found


def gaps(pictures: list[float], sounds: list[float], marks: int) -> list[float]:
    """For each flash, how long after its beep it arrived (negative: before)."""
    assert len(pictures) == len(sounds) == marks, (
        f"saw {len(pictures)} flashes and heard {len(sounds)} beeps, not {marks}"
    )
    return [p - s for p, s in zip(pictures, sounds, strict=True)]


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


def apart(video: Path, audio: Path) -> ResolvedSource:
    """A source whose picture and sound are separate files, as a lookup gives."""
    return ResolvedSource(
        "sync", lambda _url, _height: Located(video=str(video), audio=str(audio))
    )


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
    seen = await asyncio.to_thread(apart, video, audio)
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
    source = await asyncio.to_thread(apart, video, audio)
    _ = source.seek(2.0)
    later = [m for m in SYNC_MARKS if m > 2.0]
    seen = await watched(source, marks=len(later))
    assert all(abs(g) < LIP_SYNC_SECONDS for g in seen), (
        f"{seen}: two seconds in is the same moment for picture and sound"
    )
