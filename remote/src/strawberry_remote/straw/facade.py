"""`LinkVoiceSession`: `core.facade.VoiceSession` with the media sent by Straw Player.

Python keeps the gateway (join, stream create and delete); the player does the rest."""

import asyncio
import contextlib
import threading
from collections.abc import AsyncGenerator
from pathlib import Path
from types import TracebackType
from typing import final

import aiohttp
from pydantic import SecretStr
from strawberry_cord.client import PlayerClient, PlayerError
from strawberry_cord.models import (
    CodecName,
    PlanPatch,
    PlayerPatch,
    StreamServerInfo,
    VoiceServerInfo,
)
from strawberry_cord.process import PlayerProcess

from strawberry_remote.common.logs import get_logger
from strawberry_remote.core.facade import Strawberry, open_source
from strawberry_remote.core.media.source import Source
from strawberry_remote.core.media.source.types import MediaSource, StreamPlan
from strawberry_remote.core.signaling.gateway_types import (
    GatewayEvent,
    StreamServerUpdateData,
    payload_of,
)
from strawberry_remote.core.signaling.voice import (
    StreamServer,
    VoiceConnection,
    VoiceServer,
)
from strawberry_remote.core.transport.stream_connection import upload_stream_preview
from strawberry_remote.straw.playback import RemotePlayback, codec_for

logger = get_logger("link.facade")

CAMERA_KEY = ""
"""A camera rides on the voice connection: it has no stream key or RTC server."""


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


def plan_patch(plan: StreamPlan) -> PlanPatch:
    return PlanPatch(
        width=plan.width, height=plan.height, fps=plan.fps, bitrate=plan.bitrate
    )


def _codec_name(codec: str) -> CodecName:
    match codec_for(codec).name:
        case "H265":
            return "H265"
        case "VP8":
            return "VP8"
        case "VP9":
            return "VP9"
        case "AV1":
            return "AV1"
        case _:
            return "H264"


@final
class LinkVoiceSession:
    """A joined voice channel whose audio, camera or Go Live the player sends."""

    def __init__(
        self,
        client: Strawberry,
        voice: VoiceConnection,
        region: str | None,
        link: PlayerClient,
    ) -> None:
        self.client: Strawberry = client
        self.voice: VoiceConnection = voice
        self.region: str | None = region
        self.link: PlayerClient = link
        self.player_id: str = player_id(voice)

    @contextlib.asynccontextmanager
    async def open_audio(
        self,
        source: str | Source,
        *,
        codec: str = "auto",
        rtx: bool = False,
        pause_event: threading.Event | None = None,
        repeat: bool = True,
    ) -> AsyncGenerator[RemotePlayback]:
        """Send the source's audio to the channel while the block runs."""
        del rtx  # the voice connection's retransmission is the player's choice
        src = open_source(source)
        playback = RemotePlayback(
            self.link,
            self.player_id,
            src,
            codec=codec_for(codec),
            video=False,
            repeat=repeat,
            audio=True,
        )
        async with self._playing(
            playback, PlayerPatch(voice=voice_info(self.voice)), pause_event
        ):
            yield playback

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
    ) -> AsyncGenerator[RemotePlayback]:
        """Publish the source as video in the channel, as if a camera were on."""
        src = source if not isinstance(source, str) else open_source(source)
        gateway = self.client.gateway
        stream = StreamServerInfo(
            stream_key=CAMERA_KEY,
            rtc_server_id=CAMERA_KEY,
            token=self.voice.server.token,
            endpoint=self.voice.server.endpoint,
            codec=_codec_name(codec),
            rtx=rtx,
            mode="camera",
        )
        connect = PlayerPatch(
            voice=voice_info(self.voice),
            stream=stream,
            plan=plan_patch(plan or src.plan()),
        )
        playback = RemotePlayback(
            self.link,
            self.player_id,
            src,
            codec=codec_for(codec),
            video=True,
            repeat=repeat,
            audio=audio,
            lost=asyncio.Event(),
        )
        await gateway.set_video_enabled(self.voice, True)
        try:
            async with self._playing(playback, connect, pause_event):
                yield playback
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
    ) -> AsyncGenerator[RemotePlayback]:
        """Stream the source as a Go Live stream while the block runs."""
        if profile is not None or dump_rtp:
            logger.debug("encoder profile and RTP dumps are the player's own settings")
        src = source if not isinstance(source, str) else open_source(source)
        gateway = self.client.gateway
        server = await gateway.request_stream(self.voice, self.region)
        try:
            connect = PlayerPatch(
                voice=voice_info(self.voice),
                stream=_stream_info(server, _codec_name(codec), video_extension, rtx),
                plan=plan_patch(plan or src.plan()),
            )
            playback = RemotePlayback(
                self.link,
                self.player_id,
                src,
                codec=codec_for(codec),
                video=True,
                repeat=repeat,
                audio=audio,
                lost=asyncio.Event(),
            )
            async with self._playing(
                playback,
                connect,
                pause_event,
                stream=(server, _codec_name(codec), video_extension, rtx),
            ):
                if preview is not None:
                    _ = await upload_stream_preview(
                        self.client.http,
                        gateway.DISCORD_API_ENDPOINT,
                        self.client.token,
                        server.stream_key,
                        preview,
                        "image/png",
                    )
                yield playback
        finally:
            await gateway.delete_stream(server.stream_key)

    async def leave(self) -> None:
        """Let the player go, then leave the voice channel."""
        logger.info("leaving the voice channel in guild {}", self.voice.state.guild_id)
        with contextlib.suppress(PlayerError):
            await self.link.destroy_player(self.player_id)
        await self.client.gateway.leave_voice_channel(self.voice.state.guild_id)

    @contextlib.asynccontextmanager
    async def _playing(
        self,
        playback: RemotePlayback,
        connect: PlayerPatch,
        pause_event: threading.Event | None,
        *,
        stream: tuple[StreamServer, CodecName, bool, bool] | None = None,
    ) -> AsyncGenerator[None]:
        """Open the player with `connect`, follow server moves, delete it after."""
        follower: asyncio.Task[None] | None = None
        try:
            await playback.open(connect)
            if pause_event is not None and pause_event.is_set():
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
            with contextlib.suppress(PlayerError):
                await self.link.destroy_player(self.player_id)

    async def _follow(
        self, stream: tuple[StreamServer, CodecName, bool, bool] | None
    ) -> None:
        """Tell the player when Discord moves the voice server (or the stream's)."""
        gateway = self.client.gateway
        while True:
            watched = {asyncio.ensure_future(gateway.wait_for("VOICE_SERVER_UPDATE"))}
            if stream is not None:
                watched.add(
                    asyncio.ensure_future(gateway.wait_for("STREAM_SERVER_UPDATE"))
                )
            try:
                done, pending = await asyncio.wait(
                    watched, return_when=asyncio.FIRST_COMPLETED
                )
            finally:
                for future in watched:
                    _ = future.cancel()
            del pending
            for future in done:
                try:
                    event = future.result()
                except ConnectionError:
                    return
                patch = self._move(event, stream)
                if patch is not None:
                    with contextlib.suppress(PlayerError):
                        _ = await self.link.update_player(self.player_id, patch)

    def _move(
        self,
        event: GatewayEvent,
        stream: tuple[StreamServer, CodecName, bool, bool] | None,
    ) -> PlayerPatch | None:
        kind = event.get("t")
        if kind == "VOICE_SERVER_UPDATE":
            server = VoiceServer.model_validate(event["d"])
            if server.guild_id != self.voice.state.guild_id:
                return None
            logger.info("the voice server moved; telling the player")
            return PlayerPatch(voice=voice_info(self.voice, server))
        if kind == "STREAM_SERVER_UPDATE" and stream is not None:
            update = payload_of(event, StreamServerUpdateData)
            started, codec, extension, rtx = stream
            if update.get("stream_key", started.stream_key) != started.stream_key:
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


@final
class StrawLink:
    """One Straw Player node and the client connected to it, for one Discord user."""

    def __init__(
        self,
        binary: Path | None = None,
        *,
        port: int | None = None,
        survey: Path | None = None,
        base_url: str | None = None,
        password: SecretStr | None = None,
    ) -> None:
        """Start `binary` (see `PlayerProcess`), or use the node at `base_url`."""
        self._binary = binary
        self._port = port
        self._survey = survey
        self._base_url = base_url
        self._password = password
        self.process: PlayerProcess | None = None
        self._http: aiohttp.ClientSession | None = None
        self._client: PlayerClient | None = None

    @property
    def client(self) -> PlayerClient:
        if self._client is None:
            raise RuntimeError("start the link first")
        return self._client

    async def start(self, user_id: str) -> None:
        """Start (or reach) the player and open a session as `user_id`."""
        base_url, password = self._base_url, self._password
        try:
            if base_url is None or password is None:
                self.process = PlayerProcess(
                    self._binary, port=self._port, survey=self._survey
                )
                _ = await self.process.start()
                base_url, password = self.process.base_url, self.process.password
            self._http = aiohttp.ClientSession()
            self._client = PlayerClient(self._http, base_url, password, user_id)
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
        client: Strawberry,
        channel_id: str,
        guild_id: str | None = None,
        *,
        region: str | None = None,
    ) -> LinkVoiceSession:
        """Join a voice channel through the gateway; the player sends its media."""
        joined = await client.join(channel_id, guild_id, region=region)
        return LinkVoiceSession(client, joined.voice, joined.region, self.client)
