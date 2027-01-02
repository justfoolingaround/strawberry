"""What yt-dlp answers, read tolerantly into the shapes the rest of the app uses."""

from typing import Annotated, Final
from urllib.parse import parse_qs, urlparse

from pydantic import BaseModel, BeforeValidator, JsonValue, ValidationError

from strawberry_remote.common.models import Frozen
from strawberry_remote.common.tolerant import (
    OptionalText,
    dict_or_none,
    list_or_none,
    number_or_none,
)
from strawberry_remote.ext.api import ListedVideo, Listing, SourcePreference
from strawberry_remote.ext.yt_dlp import engine
from strawberry_remote.ext.yt_dlp.constants import (
    FINISHED_VIDEO_ARGS,
    LIVE_STATES,
    ORIGINAL,
    PREFERRED_THUMBNAIL_WIDTH,
    RECOGNISED,
    SUBTITLE_FORMATS,
    TIMED_TEXT,
    TRANSLATED,
    WATCH_URL,
    format_for,
)
from strawberry_remote.media.constants import (
    HIGHEST,
    PLAYLIST_LIMIT,
)
from strawberry_remote.media.source import Located, Made, SubtitleFile


class FlatEntry(BaseModel):
    """One entry of `yt-dlp --flat-playlist`."""

    url: OptionalText = None
    webpage_url: OptionalText = None
    id: OptionalText = None
    title: OptionalText = None
    duration: Annotated[float | None, BeforeValidator(number_or_none)] = None


class FlatListing(BaseModel):
    """What `yt-dlp --flat-playlist --dump-single-json` prints."""

    title: OptionalText = None
    webpage_url: OptionalText = None
    entries: Annotated[
        list[Annotated[FlatEntry | None, BeforeValidator(dict_or_none)]] | None,
        BeforeValidator(list_or_none),
    ] = None


def _headers(value: JsonValue) -> JsonValue:
    """The headers yt-dlp says a file needs; only text-to-text pairs are kept."""
    if not isinstance(value, dict):
        return None
    return {k: v for k, v in value.items() if isinstance(v, str)}


class Rendition(BaseModel):
    """One file yt-dlp chose: a picture, or a sound."""

    url: OptionalText = None
    protocol: OptionalText = None
    http_headers: Annotated[dict[str, str] | None, BeforeValidator(_headers)] = None


class Caption(BaseModel):
    """One file of captions, in one language and format."""

    url: OptionalText = None
    ext: OptionalText = None
    name: OptionalText = None
    http_headers: Annotated[dict[str, str] | None, BeforeValidator(_headers)] = None


def _captions(value: JsonValue) -> JsonValue:
    """Captions by language; anything else there is left out."""
    if not isinstance(value, dict):
        return {}
    return {
        language: [file for file in files if isinstance(file, dict)]
        for language, files in value.items()
        if isinstance(files, list)
    }


type Captions = Annotated[dict[str, list[Caption]], BeforeValidator(_captions)]


class Resolved(BaseModel):
    """What yt-dlp answers for one video with a format selected."""

    subtitles: Captions = {}
    automatic_captions: Captions = {}

    title: OptionalText = None
    url: OptionalText = None
    protocol: OptionalText = None
    http_headers: Annotated[dict[str, str] | None, BeforeValidator(_headers)] = None
    requested_formats: Annotated[
        list[Rendition] | None, BeforeValidator(list_or_none)
    ] = None


def is_playlist_url(url: str) -> bool:
    """A link that is a playlist and not a video."""
    parts = urlparse(url)
    query = parse_qs(parts.query)
    if "list" not in query:
        return False
    return "v" not in query and parts.path.rstrip("/") != "/watch"


def list_videos(
    url: str, *, limit: int = PLAYLIST_LIMIT, playlist: bool = True
) -> Listing:
    """The videos a playlist link names, without resolving any of them."""
    answer = engine.extract(
        url,
        {
            "noplaylist": not playlist,
            "extract_flat": "in_playlist",
            "playlistend": limit + 1,
        },
    )
    try:
        flat = FlatListing.model_validate(answer)
    except ValidationError as exc:
        raise engine.ResolveFailed(
            "yt-dlp gave an answer that is not a listing"
        ) from exc
    if flat.entries is None:
        page = flat.webpage_url or url
        return Listing(title=None, videos=(ListedVideo(url=page, title=flat.title),))
    videos: list[ListedVideo] = []
    for entry in flat.entries:
        if entry is None:
            continue
        page = entry.url or entry.webpage_url
        if page is None and entry.id:
            page = WATCH_URL.format(entry.id)
        if page is None or not page.startswith(("http://", "https://")):
            continue
        videos.append(ListedVideo(url=page, title=entry.title, duration=entry.duration))
    return Listing(
        title=flat.title,
        videos=tuple(videos[:limit]),
        truncated=len(videos) > limit,
    )


WRITERS: Final[tuple[Made, ...]] = ("people", "speech", "translation")
"""Who captions are by, best first."""


def captions_of(resolved: Resolved) -> tuple[SubtitleFile, ...]:
    """Every language's best file: those people made, the recognised speech once, then
    the machine translations of it."""
    found: dict[tuple[Made, str], SubtitleFile] = {}
    for language, files in resolved.subtitles.items():
        if (file := _caption(language, files)) is not None:
            found["people", language] = file
    for listed, files in resolved.automatic_captions.items():
        language = listed.removesuffix(ORIGINAL)
        if (file := _caption(language, files)) is not None:
            made = _written_by(file.url)
            _ = found.setdefault((made, language), file)
    return tuple(
        file.model_copy(update={"made": made})
        for wanted in WRITERS
        for (made, _), file in found.items()
        if made == wanted
    )


def _written_by(url: str) -> Made:
    """Who wrote captions listed as automatic: YouTube's people's are among them too."""
    parts = urlparse(url)
    query = parse_qs(parts.query)
    if TRANSLATED in query:
        return "translation"
    if parts.path == TIMED_TEXT and query.get("kind") != [RECOGNISED]:
        return "people"
    return "speech"


def _caption(language: str, files: list[Caption]) -> SubtitleFile | None:
    """The file of `files` in the format that keeps most of how they look."""
    for wanted in SUBTITLE_FORMATS:
        for file in files:
            if file.ext == wanted and file.url and file.url.startswith("http"):
                return SubtitleFile(
                    url=file.url,
                    name=file.name or language,
                    format=wanted,
                    language=language,
                    headers=file.http_headers or {},
                )
    return None


def locate(
    url: str,
    max_height: int = HIGHEST,
    *,
    finished: bool = False,
    preference: SourcePreference | None = None,
) -> Located | None:
    """Look `url` up to direct media addresses, for a picture up to `max_height`;
    `finished` when it is known not to be live, which skips what only live needs."""
    chosen = preference or SourcePreference()
    selector = format_for(max_height, chosen.points, chosen.codecs)
    options: dict[str, object] = {"noplaylist": True, "format": selector}
    if finished:
        options["extractor_args"] = FINISHED_VIDEO_ARGS
    answer = engine.extract(url, options)
    try:
        resolved = Resolved.model_validate(answer)
    except ValidationError as exc:
        raise engine.ResolveFailed("yt-dlp gave an answer that is not a video") from exc
    files = resolved.requested_formats or [
        Rendition(
            url=resolved.url,
            protocol=resolved.protocol,
            http_headers=resolved.http_headers,
        )
    ]
    usable = [f for f in files if f.url and f.url.startswith(("http://", "https://"))]
    if not usable:
        return None
    return Located(
        video=usable[0].url or "",
        audio=(usable[1].url if len(usable) > 1 else None),
        title=resolved.title,
        headers=usable[0].http_headers or {},
        hls=any((f.protocol or "").startswith("m3u8") for f in usable),
        subtitles=captions_of(resolved),
    )


class Found(Frozen):
    """One video yt-dlp's search found."""

    url: str
    title: str
    channel: str | None = None
    duration: float | None = None
    live: bool = False
    thumbnail: str | None = None


class _Thumbnail(BaseModel):
    url: OptionalText = None
    width: Annotated[float | None, BeforeValidator(number_or_none)] = None


class _Entry(BaseModel):
    id: OptionalText = None
    url: OptionalText = None
    title: OptionalText = None
    channel: OptionalText = None
    uploader: OptionalText = None
    live_status: OptionalText = None
    duration: Annotated[float | None, BeforeValidator(number_or_none)] = None
    thumbnails: Annotated[list[_Thumbnail] | None, BeforeValidator(list_or_none)] = None


class SearchResults(BaseModel):
    """Flat entries from a yt-dlp search."""

    entries: Annotated[
        list[Annotated[_Entry | None, BeforeValidator(dict_or_none)]] | None,
        BeforeValidator(list_or_none),
    ] = None


def _thumbnail_of(entry: _Entry) -> str | None:
    """The smallest picture that is still sharp in a list row."""
    pictures = [t for t in entry.thumbnails or [] if t.url]
    wide = [t for t in pictures if (t.width or 0) >= PREFERRED_THUMBNAIL_WIDTH]
    chosen = min(wide, key=lambda t: t.width or 0) if wide else None
    chosen = chosen or (max(pictures, key=lambda t: t.width or 0) if pictures else None)
    return chosen.url if chosen else None


def found_from(entry: _Entry, watch_url: str) -> Found | None:
    """Read one usable video from a search entry."""
    url = entry.url or (watch_url.format(entry.id) if entry.id else None)
    if url is None or entry.title is None or not url.startswith("https://"):
        return None
    return Found(
        url=url,
        title=entry.title,
        channel=entry.channel or entry.uploader,
        duration=entry.duration,
        live=entry.live_status in LIVE_STATES,
        thumbnail=_thumbnail_of(entry),
    )
