"""Drive the Straw Link flow against a `FakeDiscord`: the real `straw-player` holds the media.

The same scenarios as `client.py`, but Python keeps only the gateway (join, stream create and
delete); the player binary connects to the fake's voice and stream endpoints and sends.
"""

from __future__ import annotations

import contextlib
import os
import threading
from dataclasses import dataclass
from pathlib import Path

import pytest

from strawberry import Strawberry
from strawberry.app.straw.facade import LinkVoiceSession, StrawLink
from strawberry.app.straw.playback import RemotePlayback
from strawberry.core.media.source import Source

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


@dataclass
class LinkJoined:
    client: Strawberry
    link: StrawLink
    voice: LinkVoiceSession


@contextlib.asynccontextmanager
async def link_joined(fake: FakeDiscord):
    """Start the player, connect the gateway and join the fake's voice channel."""
    async with Strawberry(fake.token) as client:
        link = StrawLink(BINARY)
        await link.start(client.gateway.user_id)
        try:
            voice = await link.join(
                client, fake.channel_id, fake.guild_id, region="fake-region"
            )
            yield LinkJoined(client, link, voice)
        finally:
            await link.close()


@contextlib.asynccontextmanager
async def link_go_live(
    fake: FakeDiscord,
    clip: Path | Source,
    *,
    codec: str = "H264",
    rtx: bool = False,
    video_extension: bool = True,
    pause_event: threading.Event | None = None,
    repeat: bool = True,
):
    """Join, create a Go Live stream and have the player send `clip`. Yields
    (joined, playback, fake-side VoiceSession)."""
    source = clip if isinstance(clip, Source) else str(clip)
    async with link_joined(fake) as joined:
        async with joined.voice.open_go_live(
            source,
            codec=codec,
            rtx=rtx,
            video_extension=video_extension,
            pause_event=pause_event,
            repeat=repeat,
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


def lost(playback: RemotePlayback) -> bool:
    """Whether the player has said a connection is gone for good."""
    return playback.lost is not None and playback.lost.is_set()
