"""`LinkVoiceSession`: a joined voice channel whose media Straw Player sends.
Straw Link keeps the gateway (join, stream create and delete); the player the rest."""

import asyncio
import contextlib
from collections.abc import AsyncGenerator
from pathlib import Path
from types import TracebackType
from typing import final

import aiohttp
from pydantic import SecretStr

from strawberry_link.client import LinkClient, LinkError
from strawberry_link.constants import CAMERA_KEY
from strawberry_link.discord import Discord
from strawberry_link.gateway import GatewayClosed
from strawberry_link.gateway_types import (
    GatewayEvent,
    StreamServer,
    StreamServerUpdateData,
    VoiceConnection,
    VoiceServer,
    payload_of,
    voice_server_of,
)
from strawberry_link.logs import get_logger
from strawberry_link.models import (
    CodecName,
    PlanPatch,
    PlayerPatch,
    StreamServerInfo,
    VoiceServerInfo,
)
from strawberry_link.playback import RemotePlayback
from strawberry_link.process import PlayerProcess
from strawberry_link.tracks import Playable, codec_name, media

logger = get_logger("link.facade")

type StreamTarget = tuple[StreamServer, CodecName, bool, bool]
"""A Go Live stream and how it is sent: codec, video extension, RTX."""


def player_id(voice: VoiceConnection) -> str:
    """The player's id: the guild, or the channel of a private call."""
    return voice.state.guild_id or voice.state.channel_id or voice.state.session_id


def voice_info(
    voice: VoiceConnection, server: VoiceServer | None = None
) -> VoiceServerInfo:
    """Where the voice connection goes, from what the gateway said."""
    where = server or voice.server
    return VoiceServerInfo(
        token=where.token,
        endpoint=where.endpoint,
        session_id=voice.state.session_id,
        channel_id=voice.state.channel_id or "",
    )


def _playable(source: Playable | str) -> Playable:
    return media(source) if isinstance(source, str) else source


@final
class LinkVoiceSession:
    """A joined voice channel whose audio, camera or Go Live the player sends."""

    def __init__(
        self,
        discord: Discord,
        voice: VoiceConnection,
        region: str | None,
        link: LinkClient,
    ) -> None:
        self.discord: Discord = discord
        self.voice: VoiceConnection = voice
        self.region: str | None = region
        self.link: LinkClient = link
        self.player_id: str = player_id(voice)

    @contextlib.asynccontextmanager
    async def open_audio(
        self,
        source: Playable | str,
        *,
        codec: str = "auto",
        repeat: bool = True,
        paused: bool = False,
    ) -> AsyncGenerator[RemotePlayback]:
        """Send the source's audio to the channel while the block runs."""
        playback = RemotePlayback(
            self.link,
            self.player_id,
            _playable(source),
            codec=codec_name(codec),
            video=False,
            repeat=repeat,
            audio=True,
        )
        async with self._playing(
            playback, PlayerPatch(voice=voice_info(self.voice)), paused
        ):
            yield playback

    @contextlib.asynccontextmanager
    async def open_camera(
        self,
        source: Playable | str,
        *,
        codec: str = "auto",
        rtx: bool = False,
        repeat: bool = True,
        audio: bool | None = None,
        plan: PlanPatch | None = None,
        paused: bool = False,
    ) -> AsyncGenerator[RemotePlayback]:
        """Publish the source as video in the channel, as if a camera were on."""
        gateway = self.discord.gateway
        stream = StreamServerInfo(
            stream_key=CAMERA_KEY,
            rtc_server_id=CAMERA_KEY,
            token=self.voice.server.token,
            endpoint=self.voice.server.endpoint,
            codec=codec_name(codec),
            rtx=rtx,
            mode="camera",
        )
        connect = _connect(voice_info(self.voice), stream, plan)
        playback = RemotePlayback(
            self.link,
            self.player_id,
            _playable(source),
            codec=codec_name(codec),
            video=True,
            repeat=repeat,
            audio=audio,
        )
        await gateway.set_video_enabled(self.voice, True)
        try:
            async with self._playing(playback, connect, paused):
                yield playback
        finally:
            with contextlib.suppress(GatewayClosed):
                await gateway.set_video_enabled(self.voice, False)

    @contextlib.asynccontextmanager
    async def open_go_live(
        self,
        source: Playable | str,
        *,
        codec: str = "H264",
        rtx: bool = False,
        preview: bytes | None = None,
        video_extension: bool = True,
        repeat: bool = True,
        audio: bool | None = None,
        plan: PlanPatch | None = None,
        paused: bool = False,
    ) -> AsyncGenerator[RemotePlayback]:
        """Stream the source as a Go Live stream while the block runs."""
        name = codec_name(codec)
        gateway = self.discord.gateway
        server = await gateway.request_stream(self.voice, self.region)
        try:
            target: StreamTarget = (server, name, video_extension, rtx)
            connect = _connect(voice_info(self.voice), _stream_info(*target), plan)
            playback = RemotePlayback(
                self.link,
                self.player_id,
                _playable(source),
                codec=name,
                video=True,
                repeat=repeat,
                audio=audio,
            )
            async with self._playing(playback, connect, paused, stream=target):
                if preview is not None:
                    _ = await self.discord.upload_preview(server.stream_key, preview)
                yield playback
        finally:
            with contextlib.suppress(GatewayClosed):  # then the stream went with it
                await gateway.delete_stream(server.stream_key)

    async def leave(self) -> None:
        """Let the player go, then leave the voice channel."""
        logger.info("leaving the voice channel in guild {}", self.voice.state.guild_id)
        with contextlib.suppress(LinkError):
            await self.link.destroy_player(self.player_id)
        with contextlib.suppress(GatewayClosed):
            await self.discord.gateway.leave_voice_channel(self.voice.state.guild_id)

    @contextlib.asynccontextmanager
    async def _playing(
        self,
        playback: RemotePlayback,
        connect: PlayerPatch,
        paused: bool,
        *,
        stream: StreamTarget | None = None,
    ) -> AsyncGenerator[None]:
        """Open the player with `connect`, follow server moves, delete it after."""
        follower: asyncio.Task[None] | None = None
        try:
            await playback.open(connect)
            if paused:
                playback.pause()
            follower = asyncio.create_task(
                self._follow(stream), name="straw-link-follow"
            )
            yield
        finally:
            if follower is not None:
                _ = follower.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await follower
            await playback.close()
            with contextlib.suppress(LinkError):
                await self.link.destroy_player(self.player_id)

    async def _follow(self, stream: StreamTarget | None) -> None:
        """Tell the player when Discord moves the voice server (or the stream's)."""
        gateway = self.discord.gateway
        while True:
            watched = {asyncio.ensure_future(gateway.wait_for("VOICE_SERVER_UPDATE"))}
            if stream is not None:
                watched.add(
                    asyncio.ensure_future(gateway.wait_for("STREAM_SERVER_UPDATE"))
                )
            try:
                done, _ = await asyncio.wait(
                    watched, return_when=asyncio.FIRST_COMPLETED
                )
            finally:
                for future in watched:
                    _ = future.cancel()
            for future in done:
                try:
                    event = future.result()
                except ConnectionError:
                    return
                patch = self._move(event, stream)
                if patch is not None:
                    with contextlib.suppress(LinkError):
                        _ = await self.link.update_player(self.player_id, patch)

    def _move(
        self,
        event: GatewayEvent,
        stream: StreamTarget | None,
    ) -> PlayerPatch | None:
        kind = event.get("t")
        if kind == "VOICE_SERVER_UPDATE":
            server = voice_server_of(event)
            if server is None or server.guild_id != self.voice.state.guild_id:
                return None
            logger.info("the voice server moved; telling the player")
            return PlayerPatch(voice=voice_info(self.voice, server))
        if kind == "STREAM_SERVER_UPDATE" and stream is not None:
            update = payload_of(event, StreamServerUpdateData)
            started, codec, extension, rtx = stream
            if update.get("stream_key", started.stream_key) != started.stream_key:
                return None
            if update["endpoint"] is None:
                return None
            moved = started.model_copy(
                update={"endpoint": update["endpoint"], "token": update["token"]}
            )
            logger.info("the stream's server moved; telling the player")
            return PlayerPatch(stream=_stream_info(moved, codec, extension, rtx))
        return None


def _stream_info(
    server: StreamServer, codec: CodecName, extension: bool, rtx: bool
) -> StreamServerInfo:
    return StreamServerInfo(
        stream_key=server.stream_key,
        rtc_server_id=server.rtc_server_id,
        token=server.token,
        endpoint=server.endpoint,
        codec=codec,
        video_extension=extension,
        rtx=rtx,
        mode="go_live",
    )


def _connect(
    voice: VoiceServerInfo, stream: StreamServerInfo, plan: PlanPatch | None
) -> PlayerPatch:
    """The first patch of a video player; no plan leaves the player's own default."""
    if plan is None:
        return PlayerPatch(voice=voice, stream=stream)
    return PlayerPatch(voice=voice, stream=stream, plan=plan)


@final
class StrawLink:
    """One Straw Player node and the client connected to it, for one Discord user."""

    def __init__(
        self,
        binary: Path | None = None,
        *,
        port: int | None = None,
        base_url: str | None = None,
        password: SecretStr | None = None,
    ) -> None:
        """Start `binary` (see `PlayerProcess`), or use the node at `base_url`."""
        self._binary = binary
        self._port = port
        self._base_url = base_url
        self._password = password
        self.process: PlayerProcess | None = None
        self._http: aiohttp.ClientSession | None = None
        self._client: LinkClient | None = None

    @property
    def client(self) -> LinkClient:
        if self._client is None:
            raise RuntimeError("start the link first")
        return self._client

    async def start(self, user_id: str) -> None:
        """Start (or reach) the player and open a session as `user_id`."""
        base_url, password = self._base_url, self._password
        try:
            if base_url is None or password is None:
                self.process = PlayerProcess(self._binary, port=self._port)
                _ = await self.process.start()
                base_url, password = self.process.base_url, self.process.password
            self._http = aiohttp.ClientSession()
            self._client = LinkClient(self._http, base_url, password, user_id)
            _ = await self._client.connect()
        except BaseException:
            await self.close()
            raise

    async def close(self) -> None:
        client, self._client = self._client, None
        if client is not None:
            await client.close()
        http, self._http = self._http, None
        if http is not None:
            await http.close()
        process, self.process = self.process, None
        if process is not None:
            await process.stop()

    async def __aenter__(self) -> "StrawLink":
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        await self.close()

    async def join(
        self,
        discord: Discord,
        channel_id: str,
        guild_id: str | None = None,
        *,
        region: str | None = None,
    ) -> LinkVoiceSession:
        """Join a voice channel through the gateway; the player sends its media."""
        joined = await discord.join(channel_id, guild_id, region=region)
        return LinkVoiceSession(discord, joined.voice, joined.region, self.client)
