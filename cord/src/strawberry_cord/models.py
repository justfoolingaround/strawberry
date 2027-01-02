"""The Straw Player protocol, version 1, as frozen models (camelCase on the wire).

Secrets and addresses (tokens, media URLs, headers) stay out of `repr`."""

from typing import Annotated, ClassVar, Literal, override

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter
from pydantic.alias_generators import to_camel

type CodecName = Literal["H264", "H265", "VP8", "VP9", "AV1"]
type ConnectionKind = Literal["voice", "stream"]
type SubtitleFormat = Literal["ass", "srt", "vtt", "srv3"]
type Header = tuple[str, str]


class Wire(BaseModel):
    """The base of every protocol model: frozen, camelCase, unknown keys ignored."""

    model_config: ClassVar[ConfigDict] = ConfigDict(
        frozen=True,
        alias_generator=to_camel,
        populate_by_name=True,
        extra="ignore",
    )

    def wire(self) -> dict[str, object]:
        """The JSON body: camelCase, and only the fields that were given."""
        return self.model_dump(mode="json", by_alias=True, exclude_unset=True)


class TrackInfo(Wire):
    id: str
    title: str | None = None
    live: bool = False
    duration: float | None = None


class PlayerState(Wire):
    time: int = 0
    position: float = 0.0
    duration: float | None = None
    paused: bool = False
    started: bool = False
    seeking: bool = False
    seekable: bool = False
    stalled: bool = False
    buffered_until: float | None = None
    buffer_bytes: tuple[int, float] | None = None
    buffer_complete: bool = False
    finished: bool = False
    connected: bool = False
    ping: int = -1
    codec: CodecName | None = None
    route: str | None = None


class CpuStats(Wire):
    cores: int = 0
    process_load: float = 0.0
    per_core: tuple[float, ...] = ()


class MemoryStats(Wire):
    rss_bytes: int = 0


class StreamStats(Wire):
    guild_id: str
    frames_sent: int = 0
    frames_dropped: int = 0
    audio_sent: int = 0
    bitrate: int = 0
    fps: float = 0.0
    nacks: int = 0
    rtx: int = 0
    plis: int = 0
    lag_ms: float = 0.0
    slips: int = 0
    route: str | None = None


class Stats(Wire):
    players: int = 0
    playing_players: int = 0
    uptime_ms: int = 0
    cpu: CpuStats = CpuStats()
    memory: MemoryStats = MemoryStats()
    streams: tuple[StreamStats, ...] = ()


class ProbeRequest(Wire):
    url: Annotated[str, Field(repr=False)]
    headers: Annotated[tuple[Header, ...], Field(repr=False)] = ()


class StillRequest(ProbeRequest):
    at: float
    max_width: int


class VideoInfo(Wire):
    """The picture of a source; codec and pixel format as FFmpeg names them."""

    codec: str
    width: int
    height: int
    fps: float | None = None
    bitrate: int | None = None
    pixel_format: str = ""
    b_frames: bool = False


class AudioInfo(Wire):
    codec: str
    sample_rate: int
    channels: int
    bitrate: int | None = None


class SubtitleInfo(Wire):
    """A subtitle stream inside a source; `text` is False for drawn pictures."""

    index: int
    codec: str
    language: str | None = None
    title: str | None = None
    default: bool = False
    forced: bool = False
    text: bool = True


class MediaInfo(Wire):
    """What the player found in a source."""

    duration: float | None = None
    video: VideoInfo | None = None
    audio: AudioInfo | None = None
    subtitles: tuple[SubtitleInfo, ...] = ()


class Ready(Wire):
    op: Literal["ready"]
    resumed: bool
    session_id: str
    version: str


class PlayerUpdate(Wire):
    op: Literal["playerUpdate"]
    guild_id: str
    state: PlayerState


class StatsMessage(Stats):
    op: Literal["stats"]


class TrackException(Wire):
    message: str
    severity: Literal["common", "suspicious", "fault"]
    cause: str = ""


class TrackStartEvent(Wire):
    op: Literal["event"]
    type: Literal["TrackStartEvent"]
    guild_id: str
    track: TrackInfo


type EndReason = Literal["finished", "loadFailed", "stopped", "replaced", "cleanup"]


class TrackEndEvent(Wire):
    op: Literal["event"]
    type: Literal["TrackEndEvent"]
    guild_id: str
    track: TrackInfo
    reason: EndReason


class TrackExceptionEvent(Wire):
    op: Literal["event"]
    type: Literal["TrackExceptionEvent"]
    guild_id: str
    track: TrackInfo
    exception: TrackException


class TrackStuckEvent(Wire):
    op: Literal["event"]
    type: Literal["TrackStuckEvent"]
    guild_id: str
    track: TrackInfo
    threshold_ms: int


class SubtitlesFailedEvent(Wire):
    op: Literal["event"]
    type: Literal["SubtitlesFailedEvent"]
    guild_id: str
    track: TrackInfo
    reason: str


class WebSocketClosedEvent(Wire):
    op: Literal["event"]
    type: Literal["WebSocketClosedEvent"]
    guild_id: str
    code: int
    reason: str = ""
    by_remote: bool = False
    connection: ConnectionKind


class ConnectionLostEvent(Wire):
    op: Literal["event"]
    type: Literal["ConnectionLostEvent"]
    guild_id: str
    connection: ConnectionKind


class ResourceReleasedEvent(Wire):
    op: Literal["event"]
    type: Literal["ResourceReleasedEvent"]
    guild_id: str
    resource_id: str


class KeyframeRequestedEvent(Wire):
    op: Literal["event"]
    type: Literal["KeyframeRequestedEvent"]
    guild_id: str


type Event = Annotated[
    TrackStartEvent
    | TrackEndEvent
    | TrackExceptionEvent
    | TrackStuckEvent
    | SubtitlesFailedEvent
    | WebSocketClosedEvent
    | ConnectionLostEvent
    | ResourceReleasedEvent
    | KeyframeRequestedEvent,
    Field(discriminator="type"),
]

type GuildMessage = PlayerUpdate | Event
"""What a player's subscriber is told: its state, and its events."""

type ServerMessage = Annotated[
    Ready | PlayerUpdate | StatsMessage | Event, Field(discriminator="op")
]

SERVER_MESSAGE: TypeAdapter[ServerMessage] = TypeAdapter(ServerMessage)


class Codecs(Wire):
    encode: tuple[str, ...] = ()
    decode: tuple[str, ...] = ()


class Device(Wire):
    model: str = ""
    route: str | None = None


class Info(Wire):
    version: str
    build: str = ""
    ffmpeg: str = ""
    codecs: Codecs = Codecs()
    device: Device = Device()


class VoiceServerInfo(Wire):
    """Where the voice connection goes: what the gateway's voice updates said."""

    token: Annotated[str, Field(repr=False)]
    endpoint: str
    session_id: Annotated[str, Field(repr=False)]
    channel_id: str


class StreamServerInfo(Wire):
    """Where the Go Live (or camera) stream goes, and how it is encoded."""

    stream_key: str
    rtc_server_id: str
    token: Annotated[str, Field(repr=False)]
    endpoint: str
    codec: CodecName = "H264"
    video_extension: bool = True
    rtx: bool = False
    mode: Literal["go_live", "camera"] = "go_live"


class PlanPatch(Wire):
    width: int
    height: int
    fps: int
    bitrate: int


class SubtitleRequest(Wire):
    """A subtitle file (`data` in base64, with its `format`), or a `stream` inside."""

    data: Annotated[str | None, Field(repr=False)] = None
    format: SubtitleFormat | None = None
    stream: int | None = None
    offset: float = 0.0


class TrackRequest(Wire):
    """What to play: a media URL or path, or an image (a slate) to loop."""

    kind: Literal["media", "image"]
    id: str
    title: str | None = None
    url: Annotated[str, Field(repr=False)]
    headers: Annotated[tuple[Header, ...], Field(repr=False)] = ()
    audio_url: Annotated[str | None, Field(repr=False)] = None
    audio_headers: Annotated[tuple[Header, ...], Field(repr=False)] = ()
    start: float = 0.0
    live: bool = False
    latency: Literal["relaxed", "edge"] = "relaxed"
    loop: bool = False
    audio: bool = True
    subtitles: SubtitleRequest | None = None
    resource_id: str | None = None


class PlayerPatch(Wire):
    """A change to a player; only the fields given are sent (None means null)."""

    voice: VoiceServerInfo | None = None
    stream: StreamServerInfo | None = None
    plan: PlanPatch | None = None
    track: TrackRequest | None = None
    position: float | None = None
    paused: bool | None = None
    stall: TrackRequest | None = None
    preview: bool | None = None
    subtitles: SubtitleRequest | None = None

    @override
    def wire(self) -> dict[str, object]:
        """Only the fields given; voice, stream and plan go whole (all required)."""
        body = super().wire()
        for name, value in (
            ("voice", self.voice),
            ("stream", self.stream),
            ("plan", self.plan),
        ):
            if value is not None and name in self.model_fields_set:
                body[name] = value.model_dump(mode="json", by_alias=True)
        return body


class VoiceStatus(Wire):
    connected: bool = False
    ping: int = -1


class StreamStatus(Wire):
    connected: bool = False


class Player(Wire):
    guild_id: str
    track: TrackInfo | None = None
    state: PlayerState = PlayerState()
    voice: VoiceStatus = VoiceStatus()
    stream: StreamStatus | None = None
    plan: PlanPatch | None = None


class ErrorBody(Wire):
    timestamp: int = 0
    status: int = 0
    error: str = ""
    message: str = ""
    path: str = ""


class SessionPatch(Wire):
    resuming: bool
    timeout: int


class SkipRequest(Wire):
    seconds: float


class PositionReply(Wire):
    position: float | None = None


PLAYERS: TypeAdapter[tuple[Player, ...]] = TypeAdapter(tuple[Player, ...])
