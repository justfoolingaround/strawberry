"""Drive the real client flow against a `FakeDiscord`.

This is the CLI's `run()` minus configuration and the forever-wait: the same
gateway, voice-state, stream and sender calls, in the same order, so what the
fake observes is what Discord would have observed.
"""

from __future__ import annotations

import contextlib
from dataclasses import dataclass

import aiohttp
import pytest
from strawberry_cord_testing.fake_discord import AES, FakeDiscord

from strawberry_remote.core.media.source import PlainSource
from strawberry_remote.core.playback import play as stream
from strawberry_remote.core.playback import play_voice as stream_voice_audio
from strawberry_remote.core.signaling.gateway import (
    DiscordGateway,
    create_gateway_connection,
)
from strawberry_remote.core.transport import base_connection

NEEDS_AES = pytest.mark.skipif(
    not base_connection.ENCRYPTION_MODES[AES].available(),
    reason="this machine's libsodium cannot do AES-256-GCM (no AES in the CPU)",
)
"""For a test that has the client choose AES-GCM: a Pi 4 cannot, and uses XChaCha."""


@dataclass
class Joined:
    session: aiohttp.ClientSession
    gateway: DiscordGateway
    voice: object


@contextlib.asynccontextmanager
async def joined_channel(fake: FakeDiscord):
    """Connect the gateway and join the fake's voice channel."""
    async with aiohttp.ClientSession() as session:
        async with create_gateway_connection(session, fake.token) as gateway:
            voice = await gateway.join_voice_channel(
                session, fake.channel_id, fake.guild_id, "fake-region"
            )
            yield Joined(session, gateway, voice)


@contextlib.asynccontextmanager
async def go_live(
    fake: FakeDiscord,
    clip,
    *,
    codec: str = "H264",
    profile: str | None = None,
    rtx: bool = False,
    video_extension: bool = True,
    pause_event=None,
    playbacks: list | None = None,
    repeat: bool = True,
):
    """Join, create a Go Live stream and start sending `clip`. Yields
    (joined, stream_connection, fake-side VoiceSession)."""
    source = PlainSource(str(clip))
    async with joined_channel(fake) as joined:
        conn = await joined.gateway.create_stream(
            joined.session,
            joined.voice,
            preferred_region="fake-region",
            video_codec=codec,
            video_extension=video_extension,
        )
        conn.rtx_enabled = rtx
        try:
            source.configure(conn.video_codec, profile=profile)
            async with stream(
                conn, source, pause_event=pause_event, repeat=repeat
            ) as playback:
                if playbacks is not None:
                    playbacks.append(playback)
                session = await fake.wait_for_session("stream")
                yield joined, conn, session
        finally:
            await conn.close()


@contextlib.asynccontextmanager
async def voice_audio(fake: FakeDiscord, clip, *, codec: str = "H264"):
    """Join and send only the audio of `clip` to the voice channel."""
    source = PlainSource(str(clip))
    async with joined_channel(fake) as joined:
        conn = await joined.gateway.create_voice_media(
            joined.session, joined.voice, video_codec=codec
        )
        try:
            source.configure(conn.video_codec)
            async with stream_voice_audio(conn, source):
                session = await fake.wait_for_session("voice")
                yield joined, conn, session
        finally:
            await conn.close()
