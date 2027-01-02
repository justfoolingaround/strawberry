"""Voice websocket opcodes and the JSON payloads that ride on them.

Incoming JSON is parsed once, at the boundary (`parse_packet`), and each
per-opcode payload is a TypedDict that `typed_payload` validates (pydantic). A
bad payload raises there, and the read loop logs it without dropping the
connection.
"""

import enum
from collections.abc import Mapping
from functools import cache
from typing import NotRequired, Protocol, TypedDict, cast

import aiohttp
from pydantic import TypeAdapter

from strawberry_remote.core.transport.state import CodecAdvertisement


class VoiceOpCodes(enum.IntEnum):
    IDENTIFY = 0
    SELECT_PROTOCOL = 1
    READY = 2
    HEARTBEAT = 3
    SESSION_DESCRIPTION = 4
    SPEAKING = 5
    HEARTBEAT_ACK = 6
    RESUME = 7
    HELLO = 8
    RESUMED = 9
    CLIENTS_CONNECT = 11
    VIDEO = 12
    CLIENT_DISCONNECT = 13
    SESSION_UPDATE = 14
    MEDIA_SINK_WANTS = 15
    VOICE_BACKEND_VERSION = 16
    CHANNEL_OPTIONS_UPDATE = 17
    FLAGS = 18
    SPEED_TEST = 19
    PLATFORM = 20
    DAVE_PREPARE_TRANSITION = 21
    DAVE_EXECUTE_TRANSITION = 22
    DAVE_TRANSITION_READY = 23
    DAVE_PREPARE_EPOCH = 24
    DAVE_MLS_EXTERNAL_SENDER = 25
    DAVE_MLS_KEY_PACKAGE = 26
    DAVE_MLS_PROPOSALS = 27
    DAVE_MLS_COMMIT_WELCOME = 28
    DAVE_MLS_ANNOUNCE_COMMIT_TRANSITION = 29
    DAVE_MLS_WELCOME = 30
    DAVE_MLS_INVALID_COMMIT_WELCOME = 31


class WireMessage(Protocol):
    """The parts of an `aiohttp.WSMessage` the read loop looks at."""

    @property
    def type(self) -> aiohttp.WSMsgType: ...

    @property
    def data(self) -> object: ...

    def json(self) -> object: ...


class VoicePacket(TypedDict):
    """The envelope of every JSON message: `{"op", "d", "seq"}`."""

    op: int
    d: NotRequired[object]
    seq: NotRequired[int]


class HelloPayload(TypedDict):
    heartbeat_interval: float


class ReadyStream(TypedDict):
    """A stream entry of READY: the ssrcs the server allocated for us."""

    ssrc: int
    rtx_ssrc: int
    rid: NotRequired[str]


class ReadyPayload(TypedDict):
    ssrc: int
    ip: str
    port: int
    modes: NotRequired[list[str]]
    streams: NotRequired[list[ReadyStream] | None]
    rtc_connection_id: NotRequired[str | None]
    experiments: NotRequired[list[str] | None]


class SessionDescriptionPayload(TypedDict):
    mode: str
    secret_key: list[int]
    audio_codec: NotRequired[str | None]
    video_codec: NotRequired[str | None]
    dave_protocol_version: NotRequired[int]


class ClientsConnectPayload(TypedDict):
    user_ids: list[str]


class ClientDisconnectPayload(TypedDict):
    user_id: str


class PrepareTransitionPayload(TypedDict):
    transition_id: int
    protocol_version: int


class ExecuteTransitionPayload(TypedDict):
    transition_id: int


class PrepareEpochPayload(TypedDict):
    epoch: int
    protocol_version: int


class ResumeInfo(TypedDict):
    """What a RESUME needs to identify the session (`seq_ack` is added)."""

    server_id: str | int | None
    session_id: str
    token: str


class SpeakingPayload(TypedDict):
    speaking: int
    delay: int
    ssrc: int


class HeartbeatPayload(TypedDict):
    t: int
    seq_ack: int


class MaxResolution(TypedDict):
    type: str
    width: int
    height: int


class VideoStream(TypedDict):
    type: str
    rid: str
    ssrc: int
    active: bool
    quality: int
    rtx_ssrc: int
    max_bitrate: int
    max_framerate: int
    max_resolution: MaxResolution


class VideoPayload(TypedDict):
    audio_ssrc: int
    video_ssrc: int
    rtx_ssrc: int
    streams: list[VideoStream]


class SelectProtocolAddress(TypedDict):
    address: str
    port: int
    mode: str


class SelectProtocolPayload(TypedDict):
    protocol: str
    codecs: list[CodecAdvertisement]
    data: SelectProtocolAddress
    rtc_connection_id: NotRequired[str]
    experiments: NotRequired[list[str]]


class IdentifyStream(TypedDict):
    type: str
    rid: str
    quality: int


class IdentifyPayload(TypedDict):
    server_id: str | int | None
    user_id: str
    session_id: str
    token: str
    max_dave_protocol_version: int
    video: bool
    streams: list[IdentifyStream]


class MediaConnectionOptions(TypedDict):
    """Keyword arguments of `open_media_connection` and its wrappers."""

    endpoint: str
    user_id: str
    channel_id: str | None
    session_id: str
    token: str
    guild_id: NotRequired[str | int | None]
    rtc_server_id: NotRequired[str | int | None]
    stream_key: NotRequired[str | None]
    dave_channel_id: NotRequired[str | None]
    video_codec: NotRequired[str]
    video_extension: NotRequired[bool]
    camera: NotRequired[bool]
    stream_type: NotRequired[str]


def parse_packet(raw: object) -> VoicePacket:
    """Check the envelope of a decoded JSON message."""
    if not isinstance(raw, dict):
        raise ValueError(f"not a voice packet: {raw!r}")
    envelope = cast("dict[str, object]", raw)
    if not isinstance(envelope.get("op"), int):
        raise ValueError(f"not a voice packet: {raw!r}")
    return cast("VoicePacket", cast("object", envelope))


def payload_dict(raw: object) -> dict[str, object]:
    """The `d` of a packet as a mapping; a missing or null `d` is empty."""
    if not raw:
        return {}
    if not isinstance(raw, dict):
        raise ValueError(f"voice payload is not an object: {raw!r}")
    return cast("dict[str, object]", raw)


@cache
def _adapter[P](kind: type[P]) -> TypeAdapter[P]:
    return TypeAdapter(kind)


def typed_payload[P](kind: type[P], data: Mapping[str, object]) -> P:
    """`data` as the TypedDict `kind`, checked: a missing or mistyped field is a
    `ValidationError` naming it, at the edge, not a `KeyError` further in."""
    return _adapter(kind).validate_python(data)


def media_sink_wants(
    data: Mapping[str, object],
) -> tuple[dict[int, int], object, object]:
    """Split op 15 into `({ssrc: quality}, any, pixelCounts)`."""
    wants = {
        int(ssrc): int(cast("int", value))
        for ssrc, value in data.items()
        if ssrc not in ("any", "pixelCounts")
    }
    return wants, data.get("any"), data.get("pixelCounts")
