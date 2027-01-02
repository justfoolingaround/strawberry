"""`DiscordLine`: where the player connects, kept right while Discord moves things."""

import contextlib
from collections.abc import Awaitable, Callable
from typing import Literal, final

from strawberry_cord.constants import CAMERA_KEY
from strawberry_cord.discord import Discord, Joined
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
    SessionPatch,
    StreamServerInfo,
    VoiceServerInfo,
    Wire,
)

logger = get_logger("cord.line")

type Rejoin = Callable[[], Awaitable[Joined]]


def voice_info(
    voice: VoiceConnection, user_id: str, server: VoiceServer | None = None
) -> VoiceServerInfo:
    """Where the voice connection goes, from what the gateway said."""
    where = server or voice.server
    state = voice.state
    return VoiceServerInfo(
        user_id=user_id,
        server_id=state.guild_id or state.channel_id or state.session_id,
        token=where.token,
        endpoint=where.endpoint,
        session_id=state.session_id,
        channel_id=state.channel_id or "",
    )


class Shown(Wire):
    """How a picture goes out: as Go Live or as a camera, and its encoding."""

    mode: Literal["go_live", "camera"]
    codec: CodecName
    video_extension: bool = True
    rtx: bool = False


@final
class DiscordLine:
    """The voice connection and, for a picture, the stream or camera on it."""

    def __init__(
        self,
        discord: Discord,
        voice: VoiceConnection,
        region: str | None,
        rejoin: Rejoin,
        shown: Shown | None = None,
    ) -> None:
        self._discord = discord
        self._joined = voice
        self._region = region
        self._rejoin = rejoin
        self._shown = shown
        self.voice: VoiceServerInfo = voice_info(voice, discord.user_id)
        self.stream: StreamServerInfo | None = None

    async def open(self) -> None:
        """Ask Discord for the stream, or turn the camera on."""
        shown = self._shown
        if shown is None:
            return
        if shown.mode == "camera":
            # It rides on the voice connection: it has no key or server of its own.
            server = StreamServer(
                stream_key=CAMERA_KEY,
                rtc_server_id=CAMERA_KEY,
                token=self.voice.token,
                endpoint=self.voice.endpoint,
            )
            await self._discord.gateway.set_video_enabled(self._joined, True)
        else:
            server = await self._discord.gateway.request_stream(
                self._joined, self._region
            )
        self.stream = StreamServerInfo(
            stream_key=server.stream_key,
            rtc_server_id=server.rtc_server_id,
            token=server.token,
            endpoint=server.endpoint,
            codec=shown.codec,
            video_extension=shown.video_extension,
            rtx=shown.rtx,
            mode=shown.mode,
        )

    async def close(self) -> None:
        """Delete the stream, or turn the camera off."""
        stream, self.stream = self.stream, None
        if stream is None:
            return
        with contextlib.suppress(GatewayClosed):  # then it went with the gateway
            if stream.mode == "camera":
                await self._discord.gateway.set_video_enabled(self._joined, False)
            else:
                await self._discord.gateway.delete_stream(stream.stream_key)

    async def renew(self) -> None:
        """Leave and join again, and start the stream again, for new details."""
        await self.close()
        joined = await self._rejoin()
        self._joined, self._region = joined.voice, joined.region
        self.voice = voice_info(joined.voice, self._discord.user_id)
        await self.open()

    def moved(self, event: GatewayEvent) -> SessionPatch | None:
        """Follow what the gateway says; what to tell the player, if it concerns it."""
        match event.get("t"):
            case "VOICE_SERVER_UPDATE":
                return self._voice_moved(voice_server_of(event))
            case "STREAM_SERVER_UPDATE":
                return self._stream_moved(payload_of(event, StreamServerUpdateData))
            case _:
                return None

    def _voice_moved(self, server: VoiceServer | None) -> SessionPatch | None:
        if server is None or server.guild_id != self._joined.state.guild_id:
            return None
        joined = VoiceConnection(state=self._joined.state, server=server)
        voice = voice_info(joined, self._discord.user_id)
        if voice == self.voice:
            return None  # it is where we joined
        logger.info("the voice server moved; telling the player")
        self._joined, self.voice = joined, voice
        if self.stream is not None and self.stream.mode == "camera":
            self.stream = self.stream.model_copy(
                update={"token": server.token, "endpoint": server.endpoint}
            )
        return SessionPatch(voice=self.voice)

    def _stream_moved(self, update: StreamServerUpdateData) -> SessionPatch | None:
        stream = self.stream
        if stream is None or stream.mode != "go_live":
            return None
        if update.get("stream_key", stream.stream_key) != stream.stream_key:
            return None
        if update["endpoint"] is None:
            return None  # its successor is announced once there is one
        logger.info("the stream's server moved; telling the player")
        self.stream = stream.model_copy(
            update={"endpoint": update["endpoint"], "token": update["token"]}
        )
        return SessionPatch(stream=self.stream)
