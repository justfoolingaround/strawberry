"""Opcodes and payload shapes of Discord's main gateway, as Cord uses them."""

import enum
from typing import Annotated, NotRequired, TypedDict, cast

from pydantic import Field

from strawberry_cord.base import Frozen


class DiscordGatewayOPCodes(enum.IntEnum):
    DISPATCH = 0
    HEARTBEAT = 1
    IDENTIFY = 2
    VOICE_STATE_UPDATE = 4
    RESUME = 6
    RECONNECT = 7
    INVALID_SESSION = 9
    HELLO = 10
    HEARTBEAT_ACK = 11
    STREAM_CREATE = 18
    STREAM_DELETE = 19
    STREAM_SET_PAUSED = 22


class GatewayEvent(TypedDict):
    """A frame received from the gateway; `d` depends on `op` and `t`."""

    op: int
    d: object
    s: NotRequired[int | None]
    t: NotRequired[str | None]


def payload_of[P](event: GatewayEvent, kind: type[P]) -> P:
    """`d` of `event` as the TypedDict `kind`. Keys are not checked: this is
    where what Discord sent gets the type its `op` and `t` promise."""
    del kind
    return cast("P", event["d"])


class OutgoingFrame(TypedDict):
    op: DiscordGatewayOPCodes
    d: object


class HelloData(TypedDict):
    heartbeat_interval: float


class UserData(TypedDict, total=False):
    id: str
    username: str
    global_name: str | None
    avatar: Annotated[str | None, "the avatar's hash, not an address"]


class ChannelData(TypedDict, total=False):
    """A channel of a guild. Some payloads strip `type`."""

    id: str
    name: str
    type: int


class GuildProperties(TypedDict, total=False):
    name: str
    icon: str | None


class VoiceStateData(TypedDict, total=False):
    user_id: str
    channel_id: Annotated[str | None, "null once the user has left"]


class GuildData(TypedDict, total=False):
    """A guild as READY lists it. The name and icon have lived at the top
    level and under `properties`, depending on the payload."""

    id: str
    name: str
    icon: str | None
    properties: GuildProperties | None
    channels: list[ChannelData]
    voice_states: list[VoiceStateData]


class PrivateChannelData(TypedDict, total=False):
    """A direct message or group chat. The people in it are either inline
    (`recipients`) or only their ids (`recipient_ids`), described in `users`."""

    id: str
    type: int
    name: str | None
    icon: str | None
    last_message_id: str | None
    recipients: list[UserData]
    recipient_ids: list[str]


class ReadyData(TypedDict):
    session_id: NotRequired[str]
    resume_gateway_url: NotRequired[str]
    user: Annotated[NotRequired[UserData], "the account itself"]
    private_channels: NotRequired[list[PrivateChannelData]]
    users: Annotated[
        NotRequired[list[UserData]],
        "the people those channels name, when READY lists channels by recipient id",
    ]
    guilds: NotRequired[list[GuildData]]


class StreamCreateData(TypedDict):
    """`d` of the STREAM_CREATE dispatch."""

    stream_key: str
    rtc_server_id: str


class StreamServerUpdateData(TypedDict):
    """`d` of the STREAM_SERVER_UPDATE dispatch; no endpoint while none is free."""

    endpoint: str | None
    token: str
    stream_key: NotRequired[str]


class IdentifyData(TypedDict):
    token: str
    capabilities: int
    properties: dict[str, str]
    compress: bool


class ResumeData(TypedDict):
    token: str
    session_id: str
    seq: int | None


class VoiceStateUpdateData(TypedDict):
    guild_id: str | None
    channel_id: str | None
    self_mute: bool
    self_deaf: bool
    self_video: bool
    preferred_region: NotRequired[str | None]


class StreamCreateRequest(TypedDict):
    type: str
    guild_id: str | None
    channel_id: str | None
    preferred_region: str | None


class StreamSetPausedData(TypedDict):
    stream_key: str | None
    paused: bool


class StreamKeyData(TypedDict):
    stream_key: str


class VoiceRegion(TypedDict):
    """One entry of `GET /voice/regions`."""

    id: str
    optimal: NotRequired[bool]
    deprecated: NotRequired[bool]
    vip: NotRequired[bool]


class GatewayInfo(TypedDict):
    """Response of `GET /gateway`."""

    url: str


class VoiceState(Frozen):
    """Our own VOICE_STATE_UPDATE: which channel, in which session."""

    user_id: str
    channel_id: str | None
    guild_id: str | None = None
    session_id: Annotated[str, Field(repr=False)]


class VoiceServer(Frozen):
    """A VOICE_SERVER_UPDATE: where the voice connection goes."""

    token: Annotated[str, Field(repr=False)]
    guild_id: Annotated[str | None, Field(description="null for a call")] = None
    channel_id: str | None = None
    endpoint: str


class VoiceServerUpdateData(TypedDict):
    """`d` of the VOICE_SERVER_UPDATE dispatch; no endpoint while none is free."""

    endpoint: str | None


def voice_server_of(event: GatewayEvent) -> VoiceServer | None:
    """The server a VOICE_SERVER_UPDATE names, if it names one."""
    if payload_of(event, VoiceServerUpdateData)["endpoint"] is None:
        return None
    return VoiceServer.model_validate(event["d"])


class VoiceConnection(Frozen):
    state: VoiceState
    server: VoiceServer


class StreamServer(Frozen):
    """A Go Live stream Discord made: where to connect it, not yet connected."""

    stream_key: str
    rtc_server_id: str
    endpoint: str
    token: Annotated[str, Field(repr=False)]
