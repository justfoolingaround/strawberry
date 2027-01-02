"""The Straw Player protocol, version 2, as frozen models (camelCase on the wire).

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


class SessionState(Wire):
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
    session_id: str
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
    sessions: int = 0
    playing: int = 0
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


class VoiceStatus(Wire):
    connected: bool = False
    ping: int = -1


class StreamStatus(Wire):
    connected: bool = False


class PlanPatch(Wire):
    width: int
    height: int
    fps: int
    bitrate: int


class Session(Wire):
    id: str
    track: TrackInfo | None = None
    state: SessionState = SessionState()
    voice: VoiceStatus = VoiceStatus()
    stream: StreamStatus | None = None
    plan: PlanPatch | None = None


class Ready(Wire):
    """The first message of a connection: the sessions the player has for us."""

    op: Literal["ready"]
    version: str
    node: str = ""
    resumed: bool
    """Whether we missed nothing: what happened meanwhile follows."""
    sessions: tuple[Session, ...] = ()


class Draining(Wire):
    """The player is stopping: no new sessions, and the present ones end soon."""

    op: Literal["draining"]
    left_ms: int


class SessionUpdate(Wire):
    op: Literal["sessionUpdate"]
    session_id: str
    state: SessionState


class StatsMessage(Stats):
    op: Literal["stats"]


class TrackException(Wire):
    message: str
    severity: Literal["common", "suspicious", "fault"]
    cause: str = ""


class TrackStartEvent(Wire):
    op: Literal["event"]
    type: Literal["TrackStartEvent"]
    session_id: str
    track: TrackInfo


type EndReason = Literal["finished", "loadFailed", "stopped", "replaced", "cleanup"]


class TrackEndEvent(Wire):
    op: Literal["event"]
    type: Literal["TrackEndEvent"]
    session_id: str
    track: TrackInfo
    reason: EndReason


class TrackExceptionEvent(Wire):
    op: Literal["event"]
    type: Literal["TrackExceptionEvent"]
    session_id: str
    track: TrackInfo
    exception: TrackException


class TrackStuckEvent(Wire):
    op: Literal["event"]
    type: Literal["TrackStuckEvent"]
    session_id: str
    track: TrackInfo
    threshold_ms: int


class SubtitlesFailedEvent(Wire):
    op: Literal["event"]
    type: Literal["SubtitlesFailedEvent"]
    session_id: str
    track: TrackInfo
    reason: str


class WebSocketClosedEvent(Wire):
    op: Literal["event"]
    type: Literal["WebSocketClosedEvent"]
    session_id: str
    code: int
    reason: str = ""
    by_remote: bool = False
    connection: ConnectionKind


class ConnectionLostEvent(Wire):
    op: Literal["event"]
    type: Literal["ConnectionLostEvent"]
    session_id: str
    connection: ConnectionKind


class ResourceReleasedEvent(Wire):
    op: Literal["event"]
    type: Literal["ResourceReleasedEvent"]
    session_id: str
    resource_id: str


class KeyframeRequestedEvent(Wire):
    op: Literal["event"]
    type: Literal["KeyframeRequestedEvent"]
    session_id: str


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

type SessionMessage = SessionUpdate | Event
"""What a session's subscriber is told: its state, and its events."""

type ServerMessage = Annotated[
    Ready | SessionUpdate | StatsMessage | Event | Draining, Field(discriminator="op")
]

SERVER_MESSAGE: TypeAdapter[ServerMessage] = TypeAdapter(ServerMessage)


class Codecs(Wire):
    encode: tuple[str, ...] = ()
    decode: tuple[str, ...] = ()


class Device(Wire):
    model: str = ""
    route: str | None = None


class ClientInfo(Wire):
    """Who we are to the player, and what we may do; None: as much as we like."""

    name: str = ""
    sessions: int | None = None
    streams: int | None = None
    local_files: bool = False
    operator: bool = False


class NodeInfo(Wire):
    """What the player is, and how busy: `load` 1 is the whole machine."""

    version: str
    id: str = ""
    build: str = ""
    ffmpeg: str = ""
    codecs: Codecs = Codecs()
    device: Device = Device()
    sessions: int = 0
    load: float = 0.0
    capacity: float | None = None
    draining: bool = False
    client: ClientInfo = ClientInfo()


class VoiceServerInfo(Wire):
    """Where the voice connection goes: what the gateway's voice updates said.
    `server_id` is the guild, or the channel of a private call."""

    user_id: str
    server_id: str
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


class SessionPatch(Wire):
    """A session, or a change to one: only the fields given are sent (None: null)."""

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


class ErrorBody(Wire):
    timestamp: int = 0
    status: int = 0
    code: str = ""
    message: str = ""
    path: str = ""


class SkipRequest(Wire):
    seconds: float


class PositionReply(Wire):
    position: float | None = None


SESSIONS: TypeAdapter[tuple[Session, ...]] = TypeAdapter(tuple[Session, ...])
