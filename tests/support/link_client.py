"""Drive Straw Link against a `FakeDiscord`: the real `straw-player` holds the media.

Straw Link keeps the gateway (join, stream create and delete); the player binary connects
to the fake's voice and stream endpoints and sends."""

from __future__ import annotations

import contextlib
import os
from dataclasses import dataclass
from pathlib import Path

import pytest
from strawberry_link.discord import Discord
from strawberry_link.facade import LinkVoiceSession, StrawLink
from strawberry_link.models import PlanPatch
from strawberry_link.tracks import Media, media

from .fake_discord import FakeDiscord

ROOT = Path(__file__).resolve().parents[2]
BINARY = Path(
    os.environ.get(
        "STRAW_PLAYER", ROOT / "player" / "target" / "debug" / "straw-player"
    )
)

NEEDS_PLAYER = pytest.mark.skipif(
    not BINARY.is_file(),
    reason="straw-player is not built (cargo build -p straw-player)",
)
"""For a test that runs the real player binary."""

CLIP_PLAN = PlanPatch(width=320, height=240, fps=30, bitrate=4_000_000)
"""The generated clip's own size and rate, at the bitrate the Python engine chose for it."""


@dataclass
class LinkJoined:
    discord: Discord
    link: StrawLink
    voice: LinkVoiceSession


@contextlib.asynccontextmanager
async def link_joined(fake: FakeDiscord):
    """Start the player, connect the gateway and join the fake's voice channel."""
    async with Discord(fake.token) as discord:
        link = StrawLink(BINARY)
        await link.start(discord.user_id)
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
