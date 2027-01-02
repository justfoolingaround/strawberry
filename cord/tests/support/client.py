"""Drive Cord against a `FakeDiscord`: the real `straw-player` holds the media.

Cord keeps the gateway (join, stream create and delete); the player binary connects
to the fake's voice and stream endpoints and sends."""

from __future__ import annotations

import contextlib
from dataclasses import dataclass
from pathlib import Path

from strawberry_cord.discord import Discord
from strawberry_cord.facade import Cord, VoiceSession
from strawberry_cord.models import PlanPatch
from strawberry_cord.tracks import Media, media
from strawberry_cord_testing.binary import BINARY
from strawberry_cord_testing.fake_discord import FakeDiscord

CLIP_PLAN = PlanPatch(width=320, height=240, fps=30, bitrate=4_000_000)
"""The generated clip's own size and rate, at the bitrate the Python engine chose for it."""


@dataclass
class LinkJoined:
    discord: Discord
    link: Cord
    voice: VoiceSession


@contextlib.asynccontextmanager
async def link_joined(fake: FakeDiscord):
    """Start the player, connect the gateway and join the fake's voice channel."""
    async with Discord(fake.token) as discord:
        link = Cord(BINARY)
        await link.connect(discord.user_id)
        try:
            voice = await link.join(
                discord, fake.channel_id, fake.guild_id, region="fake-region"
            )
            yield LinkJoined(discord, link, voice)
        finally:
            await link.close()


@contextlib.asynccontextmanager
async def link_go_live(
    fake: FakeDiscord,
    clip: Path | Media,
    *,
    codec: str = "H264",
    rtx: bool = False,
    video_extension: bool = True,
    paused: bool = False,
    repeat: bool = True,
    plan: PlanPatch = CLIP_PLAN,
):
    """Join, create a Go Live stream and have the player send `clip`. Yields
    (joined, playback, fake-side VoiceSession)."""
    source = clip if isinstance(clip, Media) else media(str(clip))
    async with link_joined(fake) as joined:
        async with joined.voice.open_go_live(
            source,
            codec=codec,
            rtx=rtx,
            video_extension=video_extension,
            paused=paused,
            repeat=repeat,
            plan=plan,
        ) as playback:
            session = await fake.wait_for_session("stream")
            yield joined, playback, session


@contextlib.asynccontextmanager
async def link_voice_audio(fake: FakeDiscord, clip: Path):
    """Join and have the player send only the audio of `clip` to the voice channel."""
    async with link_joined(fake) as joined:
        async with joined.voice.open_audio(str(clip)) as playback:
            session = await fake.wait_for_session("voice")
            yield joined, playback, session
