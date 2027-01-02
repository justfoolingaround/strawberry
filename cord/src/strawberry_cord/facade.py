"""`VoiceSession`: a joined voice channel whose media Straw Player sends.
Cord keeps the gateway (join, stream create and delete); the player the rest."""

import asyncio
import contextlib
from collections.abc import AsyncGenerator, Callable, Sequence
from pathlib import Path
from types import TracebackType
from typing import final

import aiohttp
from pydantic import SecretStr

from strawberry_cord.client import PlayerClient, PlayerError
from strawberry_cord.constants import CAMERA_KEY, STILL_WIDTH
from strawberry_cord.discord import Discord
from strawberry_cord.gateway import GatewayClosed
from strawberry_cord.gateway_types import (
    GatewayEvent,
    StreamServer,
    StreamServerUpdateData,
    VoiceConnection,
    VoiceServer,
    payload_of,
    voice_server_of,
)
from strawberry_cord.logs import get_logger
from strawberry_cord.models import (
    CodecName,
    MediaInfo,
    PlanPatch,
    PlayerPatch,
    StreamServerInfo,
    VoiceServerInfo,
)
from strawberry_cord.playback import Playback
from strawberry_cord.process import PlayerProcess, PlayerUnavailable, find_binary
from strawberry_cord.survey import Bitrate, ProbeResult, Survey, survey
from strawberry_cord.tracks import Media, Playable, codec_name, media

logger = get_logger("cord.facade")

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
class VoiceSession:
    """A joined voice channel whose audio, camera or Go Live the player sends."""

    def __init__(
        self,
        discord: Discord,
        voice: VoiceConnection,
        region: str | None,
        link: PlayerClient,
    ) -> None:
        self.discord: Discord = discord
        self.voice: VoiceConnection = voice
        self.region: str | None = region
        self.link: PlayerClient = link
        self.player_id: str = player_id(voice)

    @contextlib.asynccontextmanager
    async def open_audio(
        self,
        source: Playable | str,
        *,
        codec: str = "auto",
        repeat: bool = True,
        paused: bool = False,
    ) -> AsyncGenerator[Playback]:
        """Send the source's audio to the channel while the block runs."""
        playback = Playback(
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
    ) -> AsyncGenerator[Playback]:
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
        playback = Playback(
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
    ) -> AsyncGenerator[Playback]:
        """Stream the source as a Go Live stream while the block runs."""
        name = codec_name(codec)
        gateway = self.discord.gateway
        server = await gateway.request_stream(self.voice, self.region)
        try:
            target: StreamTarget = (server, name, video_extension, rtx)
            connect = _connect(voice_info(self.voice), _stream_info(*target), plan)
            playback = Playback(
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
        with contextlib.suppress(PlayerError):
            await self.link.destroy_player(self.player_id)
        with contextlib.suppress(GatewayClosed):
            await self.discord.gateway.leave_voice_channel(self.voice.state.guild_id)

    @contextlib.asynccontextmanager
    async def _playing(
        self,
        playback: Playback,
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
            follower = asyncio.create_task(self._follow(stream), name="cord-follow")
            yield
        finally:
            if follower is not None:
                _ = follower.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await follower
            await playback.close()
            with contextlib.suppress(PlayerError):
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
                    with contextlib.suppress(PlayerError):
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
class Cord:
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
        """Start `binary` (see `PlayerProcess`) with the device `survey` to follow,
        or use the node at `base_url`."""
        self._binary = binary
        self._port = port
        self._survey = survey
        self._base_url = base_url
        self._password = password
        self.process: PlayerProcess | None = None
        self._http: aiohttp.ClientSession | None = None
        self._client: PlayerClient | None = None
        self._starting = asyncio.Lock()

    @property
    def client(self) -> PlayerClient:
        if self._client is None:
            raise RuntimeError("start Cord first")
        return self._client

    async def start(self) -> None:
        """Start (or reach) the player, if it is not yet. Everything here does so by
        itself; this is for finding out early that it cannot."""
        async with self._starting:
            await self._start_once()

    async def _start_once(self) -> None:
        if self._client is not None:
            return
        base_url, password = self._base_url, self._password
        try:
            if base_url is None or password is None:
                self.process = PlayerProcess(
                    self._binary, port=self._port, survey=self._survey
                )
                _ = await self.process.start()
                base_url, password = self.process.base_url, self.process.password
            self._http = aiohttp.ClientSession()
            client = PlayerClient(self._http, base_url, password)
            _ = await client.info()
            self._client = client
        except BaseException:
            await self.close()
            raise

    async def connect(self, user_id: str) -> None:
        """Open a session with the player as Discord user `user_id` (once; another
        user's session is closed first)."""
        async with self._starting:
            await self._start_once()
            client = self.client
            if client.user_id == user_id and client.session_id is not None:
                return
            await client.close()
            _ = await client.connect(user_id)

    async def probe(self, item: Media | str) -> MediaInfo:
        """What is in a file or behind an address, as the player reads it."""
        await self.start()
        return await self.client.probe(media(item) if isinstance(item, str) else item)

    async def still(
        self, item: Media | str, at: float = 0.0, *, width: int = STILL_WIDTH
    ) -> bytes | None:
        """A JPEG of a file or address at `at` seconds; None if it has no picture."""
        await self.start()
        source = media(item) if isinstance(item, str) else item
        return await self.client.still(source, at, width=width)

    async def survey(
        self,
        progress: Callable[[ProbeResult], None] = lambda _result: None,
        *,
        bitrates: Sequence[Bitrate] = (),
    ) -> Survey:
        """Measure what this machine keeps up with (see `survey.survey`). Save the
        answer where `survey=` points, then `reload`, for the player to follow it."""
        if self._base_url is not None:
            raise PlayerUnavailable("the player runs elsewhere: survey it there")
        return await survey(find_binary(self._binary), progress, bitrates=bitrates)

    async def reload(self) -> None:
        """Start our player again, if it runs, to read its survey anew. What it was
        playing ends; joined voice channels stay joined."""
        async with self._starting:
            if self.process is not None:
                _ = await self.process.restart()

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

    async def __aenter__(self) -> "Cord":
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
    ) -> VoiceSession:
        """Join a voice channel through the gateway; the player sends its media."""
        await self.connect(discord.user_id)
        joined = await discord.join(channel_id, guild_id, region=region)
        return VoiceSession(discord, joined.voice, joined.region, self.client)
