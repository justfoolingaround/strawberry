"""`Discord`: one logged-in user, its gateway and the HTTP session behind it."""

import asyncio
import base64
import contextlib
from http import HTTPStatus
from types import TracebackType
from typing import final

import aiohttp
from pydantic import SecretStr

from strawberry_cord.base import Frozen
from strawberry_cord.constants import PREVIEW_MIME
from strawberry_cord.directory import (
    DirectInfo,
    GuildInfo,
    direct_channels,
    voice_channels,
    voice_occupants,
)
from strawberry_cord.gateway import (
    DiscordGateway,
    create_gateway_connection,
    fetch_optimal_voice_region,
)
from strawberry_cord.gateway_types import VoiceConnection
from strawberry_cord.logs import get_logger

logger = get_logger("cord.discord")


class Joined(Frozen):
    """A voice channel joined: where its voice server is, and the region asked for."""

    voice: VoiceConnection
    region: str | None


@final
class Discord:
    """`async with Discord(token)` connects the gateway; leaving closes it."""

    def __init__(
        self, token: SecretStr | str, *, session: aiohttp.ClientSession | None = None
    ) -> None:
        self.token: SecretStr = (
            token if isinstance(token, SecretStr) else SecretStr(token)
        )
        self.session: aiohttp.ClientSession | None = session
        self._stack = contextlib.AsyncExitStack()
        self._gateway: DiscordGateway | None = None

    async def __aenter__(self) -> "Discord":
        if self.session is None:
            self.session = aiohttp.ClientSession()
            _ = await self._stack.enter_async_context(self.session)
        try:
            self._gateway = await self._stack.enter_async_context(
                create_gateway_connection(self.session, self.token.get_secret_value())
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
            raise RuntimeError("use `async with Discord(...)`")
        return self._gateway

    @property
    def http(self) -> aiohttp.ClientSession:
        if self.session is None:
            raise RuntimeError("use `async with Discord(...)`")
        return self.session

    @property
    def user_id(self) -> str:
        return self.gateway.user_id

    @property
    def latency_ms(self) -> float | None:
        """The gateway's last heartbeat round trip, once there was one."""
        return self.gateway.latency or None

    @property
    def session_id(self) -> str | None:
        """Changes when Discord gives the gateway a new session: joins are then gone."""
        return self.gateway.session_id

    async def wait(self) -> None:
        """Until the gateway ends for good; raises why (`GatewayClosed`)."""
        await self.gateway.wait()

    def ended(self) -> "asyncio.Future[None]":
        """Done once the gateway has ended for good (see `wait`), however it did."""
        return self.gateway.ended()

    async def guilds(self) -> list[GuildInfo]:
        """Guilds with their voice channels, from the READY the gateway holds."""
        return voice_channels(await self.gateway.fetch_ready_state())

    async def direct_channels(self) -> list[DirectInfo]:
        """Direct messages and group chats, most recently active first."""
        return direct_channels(await self.gateway.fetch_ready_state())

    async def voice_occupants(self) -> dict[str, frozenset[str]]:
        """Who else was in each voice channel when READY came."""
        return voice_occupants(await self.gateway.fetch_ready_state())

    async def guild_of(self, channel_id: str) -> str | None:
        """The guild a channel belongs to, from READY; None for a private channel."""
        ready = await self.gateway.fetch_ready_state()
        if any(c.get("id") == channel_id for c in ready.get("private_channels", [])):
            return None
        for guild in ready.get("guilds", []):
            if any(c.get("id") == channel_id for c in guild.get("channels", [])):
                return guild.get("id")
        return None

    async def optimal_region(self) -> str | None:
        return await fetch_optimal_voice_region(
            self.http, self.gateway.DISCORD_API_ENDPOINT, self.token.get_secret_value()
        )

    async def join(
        self, channel_id: str, guild_id: str | None = None, *, region: str | None = None
    ) -> Joined:
        """Join a voice channel. A missing guild is looked up; a missing region
        is the one Discord marks optimal."""
        _ = await self.gateway.fetch_ready_state()  # a refused token says so here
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
        voice = await self.gateway.join_voice_channel(channel_id, guild_id, region)
        logger.info("joined voice channel {}", channel_id)
        return Joined(voice=voice, region=region)

    async def upload_preview(
        self, stream_key: str, picture: bytes, mime: str = PREVIEW_MIME
    ) -> bool:
        """Set the thumbnail Discord shows for a Go Live stream; True if it took it."""
        thumbnail = f"data:{mime};base64,{base64.b64encode(picture).decode()}"
        async with self.http.post(
            f"{self.gateway.DISCORD_API_ENDPOINT}/streams/{stream_key}/preview",
            headers={"Authorization": self.token.get_secret_value()},
            json={"thumbnail": thumbnail},
        ) as response:
            return response.status == HTTPStatus.NO_CONTENT
