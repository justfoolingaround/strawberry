"""`VoiceSession`: a joined voice channel whose media Straw Player sends.
Cord keeps the gateway (join, stream create and delete); the player the rest."""

import asyncio
import contextlib
import ssl
from collections.abc import AsyncGenerator, Callable, Sequence
from pathlib import Path
from types import TracebackType
from typing import final

import aiohttp
from pydantic import SecretStr

from strawberry_cord.client import PlayerClient, PlayerError
from strawberry_cord.constants import EVERY_FOLDER, STILL_WIDTH
from strawberry_cord.discord import Discord, Joined
from strawberry_cord.gateway import GatewayClosed
from strawberry_cord.gateway_types import VoiceConnection
from strawberry_cord.line import DiscordLine, Shown
from strawberry_cord.logs import get_logger
from strawberry_cord.models import MediaInfo, NodeInfo, PlanPatch
from strawberry_cord.playback import Playback
from strawberry_cord.process import PlayerProcess, PlayerUnavailable, find_binary
from strawberry_cord.survey import Bitrate, ProbeResult, Survey, survey
from strawberry_cord.tracks import Media, Playable, codec_name, media

logger = get_logger("cord.facade")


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
        self._playbacks: set[Playback] = set()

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
        line = self._line()
        playback = Playback(
            self.link,
            line,
            _playable(source),
            codec=codec_name(codec),
            video=False,
            repeat=repeat,
            audio=True,
        )
        async with self._playing(playback, line, paused):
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
        shown = Shown(mode="camera", codec=codec_name(codec), rtx=rtx)
        async with self._showing(
            shown, source, repeat=repeat, audio=audio, plan=plan, paused=paused
        ) as (playback, _line):
            yield playback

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
        shown = Shown(
            mode="go_live",
            codec=codec_name(codec),
            video_extension=video_extension,
            rtx=rtx,
        )
        async with self._showing(
            shown, source, repeat=repeat, audio=audio, plan=plan, paused=paused
        ) as (playback, line):
            if preview is not None and line.stream is not None:
                _ = await self.discord.upload_preview(line.stream.stream_key, preview)
            yield playback

    async def leave(self) -> None:
        """Let the player go, then leave the voice channel."""
        logger.info("leaving the voice channel in guild {}", self.voice.state.guild_id)
        for playback in tuple(self._playbacks):
            await playback.close()
        with contextlib.suppress(GatewayClosed):
            await self.discord.gateway.leave_voice_channel(self.voice.state.guild_id)

    async def rejoin(self) -> Joined:
        """Leave the channel and join it again, for a voice connection that works."""
        state = self.voice.state
        await self.discord.gateway.leave_voice_channel(state.guild_id)
        joined = await self.discord.join(
            state.channel_id or "", state.guild_id, region=self.region
        )
        self.voice = joined.voice
        return joined

    def _line(self, shown: Shown | None = None) -> DiscordLine:
        return DiscordLine(self.discord, self.voice, self.region, self.rejoin, shown)

    @contextlib.asynccontextmanager
    async def _showing(
        self,
        shown: Shown,
        source: Playable | str,
        *,
        repeat: bool,
        audio: bool | None,
        plan: PlanPatch | None,
        paused: bool,
    ) -> AsyncGenerator[tuple[Playback, DiscordLine]]:
        """Play `source` with its picture; no plan leaves the player's own."""
        line = self._line(shown)
        await line.open()
        try:
            playback = Playback(
                self.link,
                line,
                _playable(source),
                codec=shown.codec,
                video=True,
                repeat=repeat,
                audio=audio,
                plan=plan,
            )
            async with self._playing(playback, line, paused):
                yield playback, line
        finally:
            await line.close()

    @contextlib.asynccontextmanager
    async def _playing(
        self, playback: Playback, line: DiscordLine, paused: bool
    ) -> AsyncGenerator[None]:
        """Open the playback, follow server moves, and end it after."""
        follower: asyncio.Task[None] | None = None
        self._playbacks.add(playback)
        try:
            await playback.open(paused=paused)
            follower = asyncio.create_task(
                self._follow(playback, line), name="cord-follow"
            )
            yield
        finally:
            if follower is not None:
                _ = follower.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await follower
            self._playbacks.discard(playback)
            await playback.close()

    async def _follow(self, playback: Playback, line: DiscordLine) -> None:
        """Tell the player when Discord moves the voice server (or the stream's)."""
        gateway = self.discord.gateway
        while True:
            watched = {
                asyncio.ensure_future(gateway.wait_for(event))
                for event in ("VOICE_SERVER_UPDATE", "STREAM_SERVER_UPDATE")
            }
            try:
                done, _ = await asyncio.wait(
                    watched, return_when=asyncio.FIRST_COMPLETED
                )
            finally:
                for future in watched:
                    _ = future.cancel()
            for future in done:
                try:
                    moved = line.moved(future.result())
                except ConnectionError:
                    return
                if moved is not None:
                    with contextlib.suppress(PlayerError):
                        await playback.reconnect(moved)


@final
class Cord:
    """One Straw Player and our connection to it."""

    def __init__(
        self,
        binary: Path | None = None,
        *,
        port: int | None = None,
        survey: Path | None = None,
        media_roots: Sequence[Path] = (EVERY_FOLDER,),
        base_url: str | None = None,
        token: SecretStr | None = None,
        certificate: Path | None = None,
    ) -> None:
        """Start `binary` with the device `survey` to follow and the folders it may
        play files of, or use the player at `base_url` as the client whose `token`
        that is. `certificate` vouches for its TLS, if no public authority does."""
        self._binary = binary
        self._port = port
        self._survey = survey
        self._media_roots = tuple(media_roots)
        self._base_url = base_url
        self._token = token
        self._certificate = certificate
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
        base_url, token = self._base_url, self._token
        try:
            if base_url is None or token is None:
                self.process = PlayerProcess(
                    self._binary,
                    port=self._port,
                    survey=self._survey,
                    media_roots=self._media_roots,
                )
                _ = await self.process.start()
                base_url, token = self.process.base_url, self.process.token
            self._http = aiohttp.ClientSession()
            client = PlayerClient(self._http, base_url, token, tls=self._tls())
            _ = await client.node()
            self._client = client
        except BaseException:
            await self.close()
            raise

    def _tls(self) -> ssl.SSLContext | None:
        if self._certificate is None:
            return None
        return ssl.create_default_context(cafile=self._certificate)

    async def connect(self) -> None:
        """Connect to the player, if it is not yet."""
        async with self._starting:
            await self._start_once()
            if not self.client.open:
                _ = await self.client.connect()

    async def node(self) -> NodeInfo:
        """What the player is and how busy it is."""
        await self.start()
        return await self.client.node()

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
        playing goes on a moment later."""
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
        await self.connect()
        joined = await discord.join(channel_id, guild_id, region=region)
        return VoiceSession(discord, joined.voice, joined.region, self.client)
