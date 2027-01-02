"""The high-level API: connect, join a channel, play something.

    async with Strawberry(token) as client:
        voice = await client.join(channel_id)
        await voice.go_live("movie.mp4", codec="H264")   # until cancelled

Everything here is a thin layer over `gateway.py` (control plane) and
`playback/` (media threads); nothing in it is specific to the CLI.
"""

from __future__ import annotations

import asyncio
import contextlib
import threading
from collections.abc import AsyncGenerator
from types import TracebackType
from typing import final

import aiohttp

from strawberry_remote.common.logs import get_logger
from strawberry_remote.core.media.source import (
    PlainSource,
    ResolvedSource,
    Resolver,
    Source,
)
from strawberry_remote.core.media.source.constants import DEFAULT_MAX_HEIGHT
from strawberry_remote.core.media.source.types import MediaSource, StreamPlan
from strawberry_remote.core.playback import Playback
from strawberry_remote.core.playback import play as stream
from strawberry_remote.core.playback import play_voice as stream_voice_audio
from strawberry_remote.core.signaling.directory import (
    DirectInfo,
    GuildInfo,
    direct_channels,
    voice_channels,
    voice_occupants,
)
from strawberry_remote.core.signaling.gateway import (
    DiscordGateway,
    create_gateway_connection,
    fetch_optimal_voice_region,
)
from strawberry_remote.core.signaling.ready_lookup import (
    find_associated_guild,
    is_channel_private,
)
from strawberry_remote.core.signaling.voice import VoiceConnection
from strawberry_remote.core.transport import StreamConnection, VoiceChannelConnection

logger = get_logger("facade")


def open_source(
    target: str | Source,
    *,
    resolver: Resolver | None = None,
    max_height: int = DEFAULT_MAX_HEIGHT,
) -> Source:
    """A `Source` for a path or URL; an existing `Source` passes through."""
    if not isinstance(target, str):
        return target
    if resolver is None:
        return PlainSource(target)
    return ResolvedSource(target, resolver, max_height)


async def _run_for(gateway: DiscordGateway, duration: float | None) -> None:
    """Wait until the gateway is gone, or `duration` seconds have passed."""
    with contextlib.suppress(TimeoutError):
        await asyncio.wait_for(gateway.ended(), duration)


@final
class Strawberry:
    """One logged-in user: a gateway connection and the HTTP session behind it."""

    token: str
    session: aiohttp.ClientSession | None

    def __init__(
        self, token: str, *, session: aiohttp.ClientSession | None = None
    ) -> None:
        self.token = token
        self.session = session
        self._stack = contextlib.AsyncExitStack()
        self._gateway: DiscordGateway | None = None

    async def __aenter__(self) -> Strawberry:
        if self.session is None:
            self.session = aiohttp.ClientSession()
            _ = await self._stack.enter_async_context(self.session)
        try:
            self._gateway = await self._stack.enter_async_context(
                create_gateway_connection(self.session, self.token)
            )
        except BaseException:
            await self._stack.aclose()
            raise
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        await self._stack.aclose()

    @property
    def gateway(self) -> DiscordGateway:
        if self._gateway is None:
            raise RuntimeError("use `async with Strawberry(...)`")
        return self._gateway

    @property
    def http(self) -> aiohttp.ClientSession:
        if self.session is None:
            raise RuntimeError("use `async with Strawberry(...)`")
        return self.session

    async def guilds(self) -> list[GuildInfo]:
        """Guilds with their voice channels, from the READY the gateway holds."""
        return voice_channels(await self.gateway.fetch_ready_state())

    async def voice_occupants(self) -> dict[str, frozenset[str]]:
        """Who is in each voice channel READY described (see `directory`)."""
        return voice_occupants(await self.gateway.fetch_ready_state())

    async def direct_channels(self) -> list[DirectInfo]:
        """Direct messages and group chats, most recently active first."""
        return direct_channels(await self.gateway.fetch_ready_state())

    async def optimal_region(self) -> str | None:
        return await fetch_optimal_voice_region(
            self.http, self.gateway.DISCORD_API_ENDPOINT, self.token
        )

    async def guild_of(self, channel_id: str) -> str | None:
        """The guild a channel belongs to; None for a private channel."""
        ready = await self.gateway.fetch_ready_state()
        if is_channel_private(channel_id, ready.get("private_channels", [])):
            return None
        guild = find_associated_guild(channel_id, ready.get("guilds", []))
        return None if guild is None else guild.get("id")

    async def join(
        self,
        channel_id: str,
        guild_id: str | None = None,
        *,
        region: str | None = None,
    ) -> VoiceSession:
        """Join a voice channel. A missing guild is looked up; a missing region
        is the one Discord marks optimal."""
        if guild_id is None:
            guild_id = await self.guild_of(channel_id)
        if region is None:
            region = await self.optimal_region()
        logger.info(
            "joining voice channel {} (guild {}, region {})",
            channel_id,
            guild_id,
            region,
        )
        voice = await self.gateway.join_voice_channel(
            self.http, channel_id, guild_id, region
        )
        logger.info("joined voice channel {}", channel_id)
        return VoiceSession(self, voice, region)


@final
class VoiceSession:
    """A joined voice channel: play audio, publish a camera, or go live."""

    client: Strawberry
    voice: VoiceConnection
    region: str | None

    def __init__(
        self, client: Strawberry, voice: VoiceConnection, region: str | None
    ) -> None:
        self.client = client
        self.voice = voice
        self.region = region

    @contextlib.asynccontextmanager
    async def open_audio(
        self,
        source: str | Source,
        *,
        codec: str = "auto",
        rtx: bool = False,
        pause_event: threading.Event | None = None,
        repeat: bool = True,
    ) -> AsyncGenerator[Playback]:
        """Send the source's audio to the channel while the block runs."""
        src = open_source(source)
        media: VoiceChannelConnection = await self.client.gateway.create_voice_media(
            self.client.http, self.voice, video_codec=codec
        )
        media.rtx_enabled = rtx
        async with contextlib.AsyncExitStack() as stack:
            _ = stack.push_async_callback(media.close)
            _ = src.configure(media.video_codec, picture=False)
            async with stream_voice_audio(
                media, src, pause_event=pause_event, repeat=repeat
            ) as pb:
                yield pb

    @contextlib.asynccontextmanager
    async def open_camera(
        self,
        source: str | Source | MediaSource,
        *,
        codec: str = "auto",
        rtx: bool = False,
        pause_event: threading.Event | None = None,
        repeat: bool = True,
        audio: bool | None = None,
        plan: StreamPlan | None = None,
    ) -> AsyncGenerator[Playback]:
        """Publish the source as video in the channel, as if a camera were on."""
        src = source if not isinstance(source, str) else open_source(source)
        gateway = self.client.gateway
        await gateway.set_video_enabled(self.voice, True)
        try:
            media = await gateway.create_voice_media(
                self.client.http, self.voice, video_codec=codec, camera=True
            )
            media.rtx_enabled = rtx
            async with contextlib.AsyncExitStack() as stack:
                _ = stack.push_async_callback(media.close)
                _ = src.configure(media.video_codec, plan=plan)
                async with stream(
                    media, src, pause_event=pause_event, repeat=repeat, audio=audio
                ) as pb:
                    yield pb
        finally:
            await gateway.set_video_enabled(self.voice, False)

    @contextlib.asynccontextmanager
    async def open_go_live(
        self,
        source: str | Source | MediaSource,
        *,
        codec: str = "H264",
        profile: str | None = None,
        rtx: bool = False,
        preview: bytes | None = None,
        video_extension: bool = True,
        dump_rtp: bool = False,
        pause_event: threading.Event | None = None,
        repeat: bool = True,
        audio: bool | None = None,
        plan: StreamPlan | None = None,
    ) -> AsyncGenerator[Playback]:
        """Stream the source as a Go Live stream while the block runs."""
        src = source if not isinstance(source, str) else open_source(source)
        gateway = self.client.gateway
        live: StreamConnection = await gateway.create_stream(
            self.client.http,
            self.voice,
            preferred_region=self.region,
            video_codec=codec,
            video_extension=video_extension,
        )
        async with contextlib.AsyncExitStack() as stack:
            _ = stack.push_async_callback(live.close)
            live.dump_rtp = dump_rtp
            live.rtx_enabled = rtx
            _ = src.configure(live.video_codec, profile=profile, plan=plan)
            async with stream(
                live,
                src,
                pause_event=pause_event,
                repeat=repeat,
                audio=audio,
                lost=live.lost,
            ) as pb:
                if preview is not None:
                    _ = await live.set_preview(
                        self.client.http,
                        gateway.DISCORD_API_ENDPOINT,
                        self.client.token,
                        preview,
                        "image/png",
                    )
                yield pb

    async def leave(self) -> None:
        """Leave the voice channel."""
        logger.info("leaving the voice channel in guild {}", self.voice.state.guild_id)
        await self.client.gateway.leave_voice_channel(self.voice.state.guild_id)

    async def play(
        self,
        source: str | Source,
        *,
        codec: str = "auto",
        rtx: bool = False,
        pause_event: threading.Event | None = None,
        duration: float | None = None,
    ) -> None:
        """Send the source's audio to the channel until cancelled or `duration`."""
        async with self.open_audio(
            source, codec=codec, rtx=rtx, pause_event=pause_event
        ):
            await _run_for(self.client.gateway, duration)

    async def camera(
        self,
        source: str | Source,
        *,
        codec: str = "auto",
        rtx: bool = False,
        pause_event: threading.Event | None = None,
        duration: float | None = None,
    ) -> None:
        """Publish the source as video in the channel, as if a camera were on."""
        async with self.open_camera(
            source, codec=codec, rtx=rtx, pause_event=pause_event
        ):
            await _run_for(self.client.gateway, duration)

    async def go_live(
        self,
        source: str | Source,
        *,
        codec: str = "H264",
        profile: str | None = None,
        rtx: bool = False,
        preview: bytes | None = None,
        video_extension: bool = True,
        dump_rtp: bool = False,
        pause_event: threading.Event | None = None,
        duration: float | None = None,
    ) -> None:
        """Stream the source as a Go Live stream until cancelled or `duration`."""
        async with self.open_go_live(
            source,
            codec=codec,
            profile=profile,
            rtx=rtx,
            preview=preview,
            video_extension=video_extension,
            dump_rtp=dump_rtp,
            pause_event=pause_event,
        ):
            await _run_for(self.client.gateway, duration)
