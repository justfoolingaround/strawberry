"""
Gateway-side voice models.

Only the pydantic models of the gateway's VOICE_STATE_UPDATE /
VOICE_SERVER_UPDATE payloads. The actual media connection lives in
strawberry_remote.core.transport (UDP + DAVE, see stream_connection.py).
"""

from typing import Annotated, ClassVar

from pydantic import BaseModel, ConfigDict, Field


class VoiceState(BaseModel):
    member: dict[str, object] = {}
    user_id: str
    channel_id: str | None
    guild_id: str | None = None

    suppress: bool = False

    session_id: str

    self_video: bool
    self_mute: bool
    self_deaf: bool

    request_to_speak_timestamp: int | None = None
    mute: bool = False
    deaf: bool = False
    connected_at: int = 0


class VoiceServer(BaseModel):
    token: str
    guild_id: Annotated[
        str | None,
        Field(description="null for a call"),
    ] = None
    channel_id: str | None = None
    endpoint: str


class VoiceConnection(BaseModel):
    state: VoiceState
    server: VoiceServer


class StreamServer(BaseModel):
    """A Go Live stream Discord made: where to connect it, not yet connected."""

    model_config: ClassVar[ConfigDict] = ConfigDict(frozen=True)

    stream_key: str
    rtc_server_id: str
    endpoint: str
    token: Annotated[str, Field(repr=False)]
