"""The wire shapes of the web API: what the browser sends and receives.

The frontend is written against these (see `webui/API.md`); they are the
contract, so they live apart from the controller that fills them in.
"""

from typing import Annotated, Literal

from pydantic import BaseModel, Field, JsonValue

from strawberry_remote.constants import URL_LIMIT
from strawberry_remote.ext.api import Icon

Mode = Literal["go_live", "camera", "audio"]
Status = Literal["idle", "connecting", "playing", "paused", "error"]
Resolution = Literal["auto", "1080p", "720p", "480p", "360p", "240p"]
FrameRate = Literal["auto", 60, 30, 15]


class Item(BaseModel):
    id: str
    title: str
    kind: Annotated[
        Literal["file", "url"],
        Field(
            description="'file' is under the media folder, 'url' is anything fetched"
        ),
    ]
    detail: Annotated[
        str,
        Field(description="what to show under the title: the relative path or the URL"),
    ]
    duration: Annotated[
        float | None,
        Field(
            description="seconds, when known: files when queued, links when looked up"
        ),
    ] = None
    auto: Annotated[
        bool,
        Field(
            description="queued by autoplay, not by a person: it gives way to theirs"
        ),
    ] = False
    channel: Annotated[
        str | None,
        Field(description="who made it (a channel, an uploader), once looked up"),
    ] = None
    site: Annotated[
        str | None,
        Field(description="the name of the place it is from, like 'YouTube'"),
    ] = None
    adult: Annotated[
        bool, Field(description="from an adult source: thumbnails may be blurred")
    ] = False


class Channel(BaseModel):
    guild_id: str | None
    channel_id: str
    guild_name: str | None = None
    channel_name: str | None = None


class Settings(BaseModel):
    mode: Mode = "go_live"
    codec: str = "H264"
    profile: Literal["high", "balanced", "fast"] = "balanced"
    resolution: Annotated[
        Resolution,
        Field(description="what the stream is sent at"),
    ] = "auto"
    fps: FrameRate = "auto"
    keep_open: Annotated[
        bool,
        Field(description="keep the stream open"),
    ] = True
    adult: Annotated[
        Literal["off", "blur", "show"],
        Field(
            description=(
                "adult sources: 'off' hides them everywhere and refuses their links,"
                + " 'blur' blurs their thumbnails, 'show' does not"
            )
        ),
    ] = "off"
    incognito: Annotated[
        bool,
        Field(
            description=(
                "leave no trace on this machine: nothing goes in the history,"
                + " the saved session holds no queue, and titles stay out of the log"
            )
        ),
    ] = False
    autoplay: Annotated[
        bool,
        Field(
            description=(
                "when the queue runs out, play what the source offers next"
                + " (the next episode, YouTube's up next)"
            )
        ),
    ] = False
    subtitles: Annotated[
        Literal["auto", "off"],
        Field(
            description=(
                "'auto' shows the track in the first of `subtitle_languages`"
                + " that the item has; 'off' shows none"
            )
        ),
    ] = "auto"
    subtitle_languages: Annotated[
        list[str],
        Field(description="languages shown automatically, best first"),
    ] = ["en"]
    hardware: Annotated[
        Literal["auto", "off"],
        Field(
            description=(
                "'auto' encodes and decodes on what the device survey found to work"
                + " best, and keeps to the sizes and rates it keeps up with;"
                + " 'off' uses the CPU only"
            )
        ),
    ] = "auto"


class ExtensionSettingsChange(BaseModel):
    values: Annotated[
        dict[str, JsonValue],
        Field(
            description="the fields to set; one left out keeps its value (a secret "
            + "too), and null clears a secret"
        ),
    ]


class SettingsUpdate(BaseModel):
    mode: Mode | None = None
    codec: str | None = None
    profile: Literal["high", "balanced", "fast"] | None = None
    resolution: Resolution | None = None
    fps: FrameRate | None = None
    keep_open: bool | None = None
    adult: Literal["off", "blur", "show"] | None = None
    incognito: bool | None = None
    autoplay: bool | None = None
    subtitles: Literal["auto", "off"] | None = None
    subtitle_languages: list[str] | None = None
    hardware: Literal["auto", "off"] | None = None


class BufferingOut(BaseModel):
    """Playback has caught up with what is ready and is waiting for more."""

    have: int
    need: int
    eta: Annotated[
        float | None,
        Field(description="seconds until `have` reaches `need` at the present rate"),
    ]
    text: Annotated[
        str,
        Field(description="`2.4MiB/10MiB (for approx"),
    ]
    fraction: float


class ResumeOut(BaseModel):
    """A session that stopped without being left, and could carry on."""

    channel: str
    queued: Annotated[
        int,
        Field(description="items that would be picked up"),
    ]
    title: Annotated[
        str | None,
        Field(description="what was playing (or would play first), and how far in"),
    ] = None
    position: float = 0.0


class ForgetPlay(BaseModel):
    kind: Literal["file", "url"]
    detail: Annotated[str, Field(description="the `detail` of the row to forget")]


class Forgotten(BaseModel):
    removed: Annotated[int, Field(description="plays taken out of the history")]


class PlayedOut(BaseModel):
    """One row of the report of what was played."""

    title: str
    kind: Literal["file", "url"]
    detail: str
    source: Annotated[
        str,
        Field(
            description="what to queue it again from: the link, or the path in the "
            + "media folder; empty when it cannot be queued again"
        ),
    ] = ""
    channel: str | None
    started_at: float
    seconds: float | None
    reason: Annotated[
        str | None,
        Field(
            description="finished, skipped, stopped, failed, reopened or interrupted"
        ),
    ]


class SubtitleTrackOut(BaseModel):
    """One subtitle track on offer for the item playing."""

    id: str
    label: str
    language: Annotated[str | None, Field(description="ISO code, e.g. en or pt-br")]
    forced: bool
    default: bool


class SubtitlesOut(BaseModel):
    """What can be shown for the item playing, and what is."""

    tracks: list[SubtitleTrackOut]
    selected: Annotated[str | None, Field(description="the id of the track on screen")]
    mode: Annotated[
        str, Field(description="'auto', 'off' or the id of the track asked for")
    ]
    loading: Annotated[bool, Field(description="the chosen track is still being read")]


class SubtitleChoice(BaseModel):
    track: Annotated[str, Field(description="'auto', 'off' or a track id")]


class State(BaseModel):
    """Everything the UI shows. Pushed whole: it is small, and a client that
    only ever replaces its copy cannot get out of step."""

    status: Status
    boot: Annotated[
        str,
        Field(description="which run of the server this came from"),
    ] = ""
    rev: int = 0
    phase: Annotated[
        str | None,
        Field(description="what is happening while `status` is 'connecting'"),
    ] = None
    ready: Annotated[bool, Field(description="the Discord gateway is up")]
    channel: Channel | None
    settings: Settings
    current: Item | None
    position: Annotated[
        float,
        Field(description="seconds into the media"),
    ]
    position_at: float
    duration: float | None
    seekable: bool
    buffered: Annotated[
        float | None,
        Field(description="how far into the media what is ready to send reaches"),
    ] = None
    buffering: Annotated[
        BufferingOut | None,
        Field(
            description="set while playback is waiting on what has not been made yet"
        ),
    ] = None
    resume: Annotated[
        ResumeOut | None,
        Field(description="set when not in a channel but the last session could be"),
    ] = None
    subtitles: Annotated[
        SubtitlesOut | None,
        Field(description="set while something is playing"),
    ] = None
    queue: list[Item]
    error: str | None = None
    live: Annotated[
        bool,
        Field(description="a stream is open on the channel"),
    ] = False
    preview: Annotated[
        bool,
        Field(description="the stream can be watched from the browser"),
    ] = False
    up_next_ready: Annotated[
        bool | None,
        Field(description="the next item is already opened; null with nothing queued"),
    ] = None
    health: Annotated[
        Literal["smooth", "catching_up", "poor"] | None,
        Field(description="how the stream is holding up; null when not streaming"),
    ] = None
    behind_live: Annotated[
        float | None,
        Field(
            description="seconds between when the broadcaster captured what is "
            + "being sent and now; null unless a live stream says when it captured"
        ),
    ] = None


class ChannelOut(BaseModel):
    id: str
    name: str
    stage: bool = False


class GuildOut(BaseModel):
    id: str
    name: str
    icon: Annotated[
        str | None,
        Field(description="the server's icon, on Discord's CDN; null if it has none"),
    ] = None
    channels: list[ChannelOut]


class DirectOut(BaseModel):
    """A direct message or a group chat, joined as a call."""

    id: str
    name: str
    group: bool = False
    members: Annotated[int, Field(description="people in it other than you")] = 1
    icon: Annotated[
        str | None,
        Field(
            description="the other person's picture (or the group's), on Discord's CDN"
        ),
    ] = None


class Directory(BaseModel):
    guilds: list[GuildOut]
    direct: Annotated[
        list[DirectOut], Field(description="most recently active first")
    ] = []


class JoinRequest(BaseModel):
    channel_id: str
    guild_id: str | None = None


class EnqueueRequest(BaseModel):
    """Exactly one of `url` and `file`. `play_next` puts it at the front."""

    url: str | None = Field(default=None, max_length=URL_LIMIT)
    file: str | None = Field(default=None, max_length=1024)
    title: str | None = Field(default=None, max_length=200)
    play_next: bool = False
    playlist: Annotated[
        bool,
        Field(description="for a link that is a video inside a playlist"),
    ] = False


class ListingEntry(BaseModel):
    """One thing inside a link that holds several, playable on its own."""

    url: str
    title: str | None = None
    duration: float | None = None


class ListingOut(BaseModel):
    """What a link holds. `multiple` false: it is one thing, add it is."""

    multiple: bool
    title: str | None = None
    entries: list[ListingEntry] = []
    truncated: Annotated[
        bool, Field(description="there were more than the first `entries`")
    ] = False


class ChosenItem(BaseModel):
    url: str = Field(max_length=URL_LIMIT)
    title: str | None = Field(default=None, max_length=200)
    duration: float | None = Field(default=None, ge=0)


class EnqueueManyRequest(BaseModel):
    """The entries picked from a `ListingOut`, in the order to play them."""

    items: list[ChosenItem] = Field(min_length=1, max_length=500)
    play_next: bool = False
    title: str | None = Field(
        default=None, max_length=200, description="what they were picked from"
    )


class MoveRequest(BaseModel):
    to: int = Field(ge=0)


class SeekRequest(BaseModel):
    """Absolute `position`, or relative `delta` (either may be negative)."""

    position: float | None = Field(default=None, ge=0)
    delta: float | None = None


class LoginRequest(BaseModel):
    password: str = Field(max_length=256)


class FileEntry(BaseModel):
    name: str
    kind: Literal["dir", "file"]
    size: int | None = None


class Listing(BaseModel):
    path: Annotated[
        str, Field(description="relative to the media folder, '' for the root")
    ]
    parent: str | None
    entries: list[FileEntry]


class CodecInfo(BaseModel):
    name: str


class SearchSourceOut(BaseModel):
    """A place a search can look, as a client offers it."""

    id: str
    label: str
    hint: str
    adult: bool = False
    icon: Icon | None = None


class Info(BaseModel):
    codecs: list[str]
    modes: list[Mode]
    profiles: list[str]
    resolutions: list[str] = []
    frame_rates: list[int | str] = []
    media_browsing: bool
    search: list[SearchSourceOut] = []
    version: str
    developer_tools: bool = False
