"""Opcodes and payload shapes of Discord's main gateway."""

import enum
from typing import Annotated, NotRequired, TypedDict, cast


class DiscordGatewayOPCodes(enum.IntEnum):
    DISPATCH = 0
    HEARTBEAT = 1
    IDENTIFY = 2
    PRESENCE_UPDATE = 3
    VOICE_STATE_UPDATE = 4
    VOICE_SERVER_PING = 5
    RESUME = 6
    RECONNECT = 7
    REQUEST_GUILD_MEMBERS = 8
    INVALID_SESSION = 9
    HELLO = 10
    HEARTBEAT_ACK = 11
    CALL_CONNECT = 13
    GUILD_SUBSCRIPTIONS = 14
    LOBBY_CONNECT = 15
    LOBBY_DISCONNECT = 16
    LOBBY_VOICE_STATES_UPDATE = 17
    STREAM_CREATE = 18
    STREAM_DELETE = 19
    STREAM_WATCH = 20
    STREAM_PING = 21
    STREAM_SET_PAUSED = 22
    REQUEST_GUILD_APPLICATION_COMMANDS = 24
    EMBEDDED_ACTIVITY_LAUNCH = 25
    EMBEDDED_ACTIVITY_CLOSE = 26
    EMBEDDED_ACTIVITY_UPDATE = 27
    REQUEST_FORUM_UNREADS = 28
    REMOTE_COMMAND = 29
    GET_DELETED_ENTITY_IDS_NOT_MATCHING_HASH = 30
    REQUEST_SOUNDBOARD_SOUNDS = 31
    SPEED_TEST_CREATE = 32
    SPEED_TEST_DELETE = 33
    REQUEST_LAST_MESSAGES = 34
    SEARCH_RECENT_MEMBERS = 35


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
    user: Annotated[NotRequired[UserData], "the account itself"]
    resume_gateway_url: NotRequired[str]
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
    """`d` of the STREAM_SERVER_UPDATE dispatch."""

    endpoint: str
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
