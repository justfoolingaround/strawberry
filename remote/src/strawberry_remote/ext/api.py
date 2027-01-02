"""What an extension is, and what it can offer."""

import re
from abc import ABC, abstractmethod
from collections.abc import Mapping
from typing import Annotated, ClassVar, Literal, Protocol, Self, runtime_checkable

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    JsonValue,
    TypeAdapter,
    field_validator,
    model_validator,
)

from strawberry_remote.common.models import Frozen
from strawberry_remote.ext.constants import (
    CAPABILITY_NAMES,
    DEFAULT_RANK,
    DEFAULT_VIEWBOX,
    ICON_PATH_CHARACTERS,
    ICON_VIEWBOX,
    ID_PATTERN,
    MAX_ICON_PATH,
    SETTINGS_ENTRY,
    Capability,
)

__all__ = [
    "Capability",
    "DependencyExtension",
    "Extension",
    "ExtensionError",
    "ExtensionSettings",
    "Host",
    "Icon",
    "ListedVideo",
    "Listing",
    "Manifest",
    "MediaInfo",
    "SearchHit",
    "SettingsStore",
    "SourceExtension",
    "Streams",
]


class ExtensionError(Exception):
    """An extension failure with a message suitable for the user."""


class ExtensionSettings(BaseModel):
    """What a person may set for one extension: every field has a default and a
    title; a `SecretStr` is never shown back, only whether it is set."""

    model_config: ClassVar[ConfigDict] = ConfigDict(frozen=True, extra="forbid")


class SettingsStore(Protocol):
    """Where the app keeps what was set for each extension."""

    def stored(self, extension_id: str) -> Mapping[str, object] | None:
        """What was last kept for the extension, if anything."""
        ...

    def store(self, extension_id: str, values: Mapping[str, JsonValue]) -> None:
        """Keep these values (every field, secrets as text) for the extension."""
        ...


class Icon(Frozen):
    """A single-colour glyph restricted to SVG path data."""

    path: str
    viewbox: str = DEFAULT_VIEWBOX

    @field_validator("path")
    @classmethod
    def _only_path_data(cls, value: str) -> str:
        if not value.strip() or len(value) > MAX_ICON_PATH:
            raise ValueError(f"an icon path is 1 to {MAX_ICON_PATH} characters")
        if ICON_PATH_CHARACTERS.fullmatch(value) is None:
            raise ValueError("an icon path holds path commands and numbers only")
        return value

    @field_validator("viewbox")
    @classmethod
    def _four_numbers(cls, value: str) -> str:
        if ICON_VIEWBOX.fullmatch(value) is None:
            raise ValueError("a viewbox is four numbers: 'min-x min-y width height'")
        return value


def capabilities_from(value: object) -> object:
    """Names (`["streams", "search"]`) or an integer, as a `Capability`."""
    if isinstance(value, Capability):
        return value
    if isinstance(value, int):
        return Capability(value)
    if isinstance(value, list | tuple):
        names = [
            str(v).lower() for v in TypeAdapter(list[object]).validate_python(value)
        ]
        unknown = [n for n in names if n not in CAPABILITY_NAMES]
        if unknown:
            raise ValueError(
                f"unknown capability {unknown[0]!r}; known: "
                + ", ".join(sorted(CAPABILITY_NAMES))
            )
        found = Capability.NONE
        for name in names:
            found |= CAPABILITY_NAMES[name]
        return found
    return value


class Manifest(Frozen):
    """Identity and link claims readable without importing extension code."""

    id: str
    name: str
    description: str = ""
    version: str = "0"
    kind: Literal["source", "dependency"] = "source"
    rank: Annotated[
        int, Field(description="lower comes first, in lists and claims")
    ] = DEFAULT_RANK
    requires: tuple[str, ...] = ()
    capabilities: Annotated[Capability, BeforeValidator(capabilities_from)] = (
        Capability.NONE
    )
    hint: str = ""
    icon: Icon | None = None
    adult: Annotated[
        bool, Field(description="hidden everywhere until adult sources are turned on")
    ] = False
    pictures: Annotated[
        tuple[str, ...],
        Field(description="hosts of this source's thumbnails that want a referer"),
    ] = ()
    referer: Annotated[
        str, Field(description="the page address sent as referer for `pictures`")
    ] = ""
    hosts: tuple[str, ...] = ()
    schemes: tuple[str, ...] = ()
    patterns: tuple[str, ...] = ()
    entry: str | None = None
    settings: Annotated[
        str | None,
        Field(
            description="module:Class of its `ExtensionSettings`, in a module that "
            + "loads without the extension's own code"
        ),
    ] = None

    @field_validator("settings")
    @classmethod
    def _settings_entry(cls, value: str | None) -> str | None:
        if value is not None and SETTINGS_ENTRY.fullmatch(value) is None:
            raise ValueError(f"settings {value!r} is not module:Class")
        return value

    @field_validator("id")
    @classmethod
    def _id_is_plain(cls, value: str) -> str:
        if ID_PATTERN.fullmatch(value) is None:
            raise ValueError(
                f"id {value!r} is not lowercase ASCII letters, digits, - and _"
            )
        return value

    @field_validator("hosts", "schemes", "pictures")
    @classmethod
    def _lowercase(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        return tuple(v.strip().lower() for v in value)

    @field_validator("patterns")
    @classmethod
    def _compile(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        for pattern in value:
            try:
                _ = re.compile(pattern)
            except re.error as exc:
                raise ValueError(
                    f"{pattern!r} is not a regular expression: {exc}"
                ) from exc
        return value

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if self.name == "":
            raise ValueError("an extension has a name")
        if bool(self.capabilities & Capability.SEARCH) != bool(self.hint):
            raise ValueError("`search` and a `hint` (the box's prompt) go together")
        if self.kind == "dependency" and (
            self.capabilities or self.hosts or self.schemes or self.patterns
        ):
            raise ValueError("a dependency has no capabilities and claims no links")
        if self.kind == "source" and not (self.hosts or self.schemes or self.patterns):
            raise ValueError("a source claims links: give hosts, schemes or patterns")
        return self


class MediaInfo(Frozen):
    """What a source says about one thing, without opening it."""

    title: str
    duration: Annotated[float | None, "seconds"] = None
    channel: str | None = None
    thumbnail: str | None = None
    live: bool = False


class SubtitleLink(Frozen):
    """A subtitle file that goes with a stream: where to read it, and its name."""

    url: str
    name: str
    format: Annotated[
        str | None, "ass, srt, vtt or srv3, when `name` has no such suffix"
    ] = None
    language: str | None = None
    forced: bool = False
    made: Annotated[
        Literal["people", "speech", "translation"],
        "who wrote it; automatic ones are never picked by themselves, and machine "
        + "translations are offered only in the languages the settings name",
    ] = "people"
    headers: Mapping[str, str] = {}


class SourcePreference(Frozen):
    """Which renditions this device plays best, for sources that offer several."""

    points: Annotated[
        tuple[tuple[int, int], ...],
        "(height, fps) pairs the device keeps up with, best first; empty: no limit",
    ] = ()
    codecs: Annotated[
        tuple[str, ...], "video codecs (yt-dlp's names) to take first, if offered"
    ] = ()


class Streams(Frozen):
    """Direct playback addresses with optional headers and expiry."""

    video: str | None = None
    audio: str | None = None
    headers: Mapping[str, str] = {}
    hls: Annotated[
        bool, "the addresses are HLS playlists, which are read in Python, not by ffmpeg"
    ] = False
    expires: Annotated[float | None, "Unix seconds"] = None
    title: str | None = None
    subtitles: tuple[SubtitleLink, ...] = ()


class ListedVideo(Frozen):
    """A listing entry whose URL plays just that item."""

    url: str
    title: str | None = None
    duration: Annotated[float | None, "seconds"] = None


class Listing(Frozen):
    """What a link that names several things holds, in the order to play them."""

    title: str | None
    videos: tuple[ListedVideo, ...]
    truncated: Annotated[
        bool,
        Field(description="there were more than `limit`; these are the first"),
    ] = False


class SearchHit(Frozen):
    """One thing a search found, and everything needed to list it and queue it."""

    source: str
    url: str
    title: str
    channel: str | None = None
    duration: Annotated[float | None, "seconds"] = None
    live: bool = False
    playable: bool = True
    thumbnail: str | None = None
    detail: str | None = None
    adult: Annotated[bool, "set by the app from the source, not by the source"] = False


class Host(Protocol):
    """What an extension may ask of the app that runs it."""

    def service[T](self, extension_id: str, kind: type[T]) -> T:
        """Return the declared service."""
        ...


class Extension:
    """An extension bound to its manifest before attachment."""

    _manifest: Manifest | None = None

    @property
    def manifest(self) -> Manifest:
        """The manifest assigned by the registry."""
        if self._manifest is None:
            raise ExtensionError("an extension is used only through the registry")
        return self._manifest

    def bind(self, manifest: Manifest) -> None:
        """Tell the extension who it is. The registry does this before `attach`."""
        self._manifest = manifest

    @property
    def id(self) -> str:
        """The identifier used in manifests and service lookups."""
        return self.manifest.id

    @property
    def requires(self) -> tuple[str, ...]:
        """The dependencies declared by this extension."""
        return self.manifest.requires

    def prefer(self, preference: SourcePreference) -> None:
        """Which renditions this device plays best; given on load and on change."""
        _ = preference

    def configure(self, settings: ExtensionSettings) -> None:
        """What was set for it, before `attach` and on every change (only for an
        extension whose manifest names `settings`)."""
        _ = settings

    def attach(self, host: Host) -> None:
        """Called once, after everything in `requires` is attached."""
        _ = host

    async def close(self) -> None:
        """Let go of whatever is held open."""
        return None


@runtime_checkable
class StreamWrapper(Protocol):
    """A service that can make a stream openable by the player (see `stream-proxy`)."""

    def wrap(self, streams: Streams) -> Streams: ...

    def captured_at(self, address: str, seconds: float) -> float | None:
        """When the moment `seconds` into the stream at `address` (one `wrap` gave)
        was captured, as Unix time; None when the stream does not say."""
        ...


class DependencyExtension(Extension, ABC):
    """A provider of a service for other extensions."""

    @abstractmethod
    def service(self) -> object:
        """The object other extensions get from `host.service(id, kind)`."""


class SourceExtension(Extension):
    """A source that overrides exactly the methods its manifest declares."""

    async def peek(self, url: str) -> MediaInfo | None:
        """Return immediately available facts without a slow lookup."""
        _ = url
        return None

    async def metadata(self, url: str) -> MediaInfo | None:
        """What is known about `url` (`METADATA`), taking the time it takes."""
        _ = url
        return None

    async def streams(self, url: str, *, max_height: int) -> Streams | None:
        """Return playback addresses respecting the requested height."""
        _ = (url, max_height)
        return None

    async def release(self, url: str) -> None:
        """What `streams` gave for `url` is no longer played: let go of anything
        kept for it. Called once per item, whether or not it played."""
        _ = url

    def ytdlp_url(self, url: str) -> str | None:
        """Return the address to pass to yt-dlp."""
        _ = url
        return None

    def multiple(self, url: str) -> bool:
        """Decide from the address alone whether it names several items."""
        _ = url
        return False

    async def listing(self, url: str, *, limit: int) -> Listing | None:
        """List up to the requested number of independently playable items."""
        _ = (url, limit)
        return None

    async def following(self, url: str) -> ListedVideo | None:
        """Offer one standalone autoplay link or None at the end."""
        _ = url
        return None

    async def search(self, query: str, *, limit: int) -> list[SearchHit]:
        """The first `limit` things found for `query`, best first (`SEARCH`)."""
        _ = (query, limit)
        return []
