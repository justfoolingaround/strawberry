"""A source that yt-dlp resolves to direct URLs.

yt-dlp hands out URLs that 403 or have already expired, and the failure only
shows when something opens them - so a resolve is proved by opening it, and one
that will not open is retried with a *fresh* resolve, because the same URL never
starts working.
"""

import re
import sys
from collections.abc import Mapping
from functools import cache
from typing import Annotated, ClassVar, Protocol, Self, cast, override
from urllib.parse import parse_qs, urlparse

import yt_dlp
from av.container import InputContainer
from pydantic import BaseModel, BeforeValidator, JsonValue, ValidationError
from tenacity import (
    RetryCallState,
    Retrying,
    retry_if_exception,
    stop_after_attempt,
    wait_fixed,
)
from yt_dlp.utils import YoutubeDLError

from strawberry.common.logs import get_logger
from strawberry.core.media.source.pyav_source import PyAVSource
from strawberry.core.media.source.resolve.constants import (
    HIGHEST,
    PLAYLIST_LIMIT,
    URL,
)
from strawberry.core.media.source.resolve.listing import ListedVideo, Listing
from strawberry.core.media.source.source import (
    NoSuchStream,
    Opened,
    Source,
    SourceUnavailable,
)

logger = get_logger("sources.ytdlp")


def format_for(max_height: int = HIGHEST) -> str:
    """The yt-dlp format selector for the best picture up to `max_height`."""
    h = f"[height<={max_height}]"
    return (
        f"bestvideo{h}[protocol^=http][format_note!*=Premium]"
        "+bestaudio[protocol^=http]"
        f"/best{h}[protocol^=http][format_note!*=Premium]"
        f"/bestvideo{h}+bestaudio"
        f"/best{h}"
    )


FORMAT = format_for(HIGHEST)


def _worth_resolving_again(failure: BaseException) -> bool:
    """A stream that will not open may open from a fresh resolve; none will not."""
    return isinstance(failure, SourceUnavailable) and not isinstance(
        failure, NoSuchStream
    )


class _Session(Protocol):
    """The part of `yt_dlp.YoutubeDL` used here (the library ships no types)."""

    def __enter__(self) -> Self: ...

    def __exit__(self, *exc: object) -> None: ...

    def extract_info(self, url: str, *, download: bool) -> object: ...


class _Chatter:
    """yt-dlp's own messages, kept out of the terminal and into our log."""

    def debug(self, msg: str) -> None:
        logger.trace("yt-dlp: {}", _brief(msg))

    def info(self, msg: str) -> None:
        logger.debug("yt-dlp: {}", _brief(msg))

    def warning(self, msg: str) -> None:
        logger.debug("yt-dlp warned: {}", _brief(msg))

    def error(self, msg: str) -> None:
        logger.debug("yt-dlp failed: {}", _brief(msg))


class _ParsedOptions(Protocol):
    @property
    def ydl_opts(self) -> Mapping[str, object]: ...


class _Factory(Protocol):
    def __call__(self, params: Mapping[str, object], /) -> _Session: ...


@cache
def _configured() -> Mapping[str, object]:
    """The options yt-dlp's command line would run with here.

    The command line reads the user's own config (`~/.config/yt-dlp/config`:
    which YouTube clients to use, which JavaScript runtime, cookies, a proxy) and
    the library does not. Those settings decide whether a URL it hands out will
    open, so they are read the same way the command line reads them.
    """
    saved = sys.argv
    sys.argv = [sys.argv[0]]  # nothing of ours is a yt-dlp option
    try:
        parsed = cast("_ParsedOptions", yt_dlp.parse_options())
    finally:
        sys.argv = saved
    return parsed.ydl_opts


def _extract(url: str, options: Mapping[str, object]) -> object:
    """What yt-dlp knows about `url`, or `ResolveFailed` with its own reason.

    Run as the command line runs `--print`: `download=True` with `simulate`, so
    nothing is fetched. `download=False` is a different path in yt-dlp that skips
    checking the chosen formats, and it hands out YouTube URLs that 403 about
    half the time.
    """
    configured = _configured()
    ours = {
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "logger": _Chatter(),
        "simulate": True,
    }
    factory = cast("_Factory", cast("object", yt_dlp.YoutubeDL))
    try:
        with factory({**configured, **ours, **options}) as session:
            return session.extract_info(url, download=True)
    except YoutubeDLError as exc:
        raise ResolveFailed(_reason(str(exc))) from None


class ResolveFailed(NoSuchStream):
    """yt-dlp said no, or is not there."""


def _brief(text: str) -> str:
    """`text` with each URL cut to its host: signed media URLs run to a
    thousand characters and say nothing a person can use."""

    def host(match: re.Match[str]) -> str:
        return urlparse(match.group()).netloc.join(("<", ">"))

    return URL.sub(host, text)


def _reason(stderr: str) -> str:
    """The sentence yt-dlp is complaining with, out of its stderr."""
    for line in stderr.splitlines():
        line = line.strip()
        if line.startswith("ERROR:"):
            message = line.removeprefix("ERROR:").strip()
            if message.startswith("[") and "]" in message:
                _, _, rest = message.partition("]")
                _, _, tail = rest.partition(": ")
                message = tail or rest.strip()
            return message
    return stderr.strip().splitlines()[-1] if stderr.strip() else "unknown error"


def _text_or_nothing(value: object) -> object:
    return value if isinstance(value, str) and value else None


def _number_or_nothing(value: object) -> object:
    return value if isinstance(value, int | float) else None


def _list_or_nothing(value: JsonValue) -> JsonValue:
    return value if isinstance(value, list) else None


def _entry_or_nothing(value: JsonValue) -> JsonValue:
    return value if isinstance(value, dict) else None


type Text = Annotated[str | None, BeforeValidator(_text_or_nothing)]


class FlatEntry(BaseModel):
    """One entry of `yt-dlp --flat-playlist`."""

    url: Text = None
    webpage_url: Text = None
    id: Text = None
    title: Text = None
    duration: Annotated[float | None, BeforeValidator(_number_or_nothing)] = None


class FlatListing(BaseModel):
    """What `yt-dlp --flat-playlist --dump-single-json` prints."""

    title: Text = None
    webpage_url: Text = None
    entries: Annotated[
        list[Annotated[FlatEntry | None, BeforeValidator(_entry_or_nothing)]] | None,
        BeforeValidator(_list_or_nothing),
    ] = None


class Rendition(BaseModel):
    """One file yt-dlp chose: a picture, or a sound."""

    url: Text = None


class Resolved(BaseModel):
    """What yt-dlp answers for one video with a format selected."""

    title: Text = None
    url: Text = None
    requested_formats: Annotated[
        list[Rendition] | None, BeforeValidator(_list_or_nothing)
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
    answer = _extract(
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
        raise ResolveFailed("yt-dlp gave an answer that is not a listing") from exc
    if flat.entries is None:
        page = flat.webpage_url or url
        return Listing(title=None, videos=(ListedVideo(url=page, title=flat.title),))
    videos: list[ListedVideo] = []
    for entry in flat.entries:
        if entry is None:
            continue
        page = entry.url or entry.webpage_url
        if page is None and entry.id:
            page = f"https://www.youtube.com/watch?v={entry.id}"
        if page is None or not page.startswith(("http://", "https://")):
            continue
        videos.append(ListedVideo(url=page, title=entry.title, duration=entry.duration))
    return Listing(
        title=flat.title,
        videos=tuple(videos[:limit]),
        truncated=len(videos) > limit,
    )


class YouTubeDLPSource(Source):
    """A query, resolved to URLs and re-resolved on every acquisition."""

    ATTEMPTS: Annotated[
        ClassVar[int], "Resolve, prove it opens, and if it does not, resolve again."
    ] = 3
    RETRY_SECONDS: ClassVar[float] = 3.0

    def __init__(self, query: str, max_height: int = HIGHEST) -> None:
        self.query: str = query
        self.max_height: Annotated[
            int, "no point fetching more picture than will be sent"
        ] = max_height
        super().__init__()

    @staticmethod
    def invoke(query: str, max_height: int = HIGHEST) -> "dict[str, str] | None":
        """Resolve `query` to direct media URLs: {video, audio?, title?}."""
        answer = _extract(query, {"noplaylist": True, "format": format_for(max_height)})
        try:
            resolved = Resolved.model_validate(answer)
        except ValidationError as exc:
            raise ResolveFailed("yt-dlp gave an answer that is not a video") from exc
        files = resolved.requested_formats or [Rendition(url=resolved.url)]
        urls = [
            f.url for f in files if f.url and f.url.startswith(("http://", "https://"))
        ]
        if not urls:
            return None
        media = {"video": urls[0]}
        if len(urls) > 1:
            media["audio"] = urls[1]
        if resolved.title:
            media["title"] = resolved.title
        return media

    @override
    def acquire(self) -> Opened:
        """Resolve and prove it opens, retrying with a fresh resolve."""
        retrying = Retrying(
            retry=retry_if_exception(_worth_resolving_again),
            stop=stop_after_attempt(self.ATTEMPTS),
            wait=wait_fixed(self.RETRY_SECONDS),
            before_sleep=self._log_retry,
            retry_error_callback=self._give_up,
        )
        return retrying(self._acquire_once)

    def _log_retry(self, state: RetryCallState) -> None:
        failure = state.outcome.exception() if state.outcome else None
        logger.warning(
            "yt-dlp gave a stream that will not open ({}); "
            + "resolving again in {:.0f}s ({}/{})",
            failure,
            self.RETRY_SECONDS,
            state.attempt_number,
            self.ATTEMPTS,
        )

    def _give_up(self, state: RetryCallState) -> Opened:
        failure = state.outcome.exception() if state.outcome else None
        raise SourceUnavailable(
            f"yt-dlp gave {self.ATTEMPTS} streams for {self.query!r} and none "
            + f"would open - last error: {failure}"
        )

    def _acquire_once(self) -> Opened:
        media = self.invoke(self.query, self.max_height)
        if not media:
            raise NoSuchStream(f"yt-dlp found no stream for {self.query!r}")
        video = media["video"]
        audio = media.get("audio")
        title = media.get("title")

        try:
            probe, container = PyAVSource.probe_open(video)
        except Exception as exc:
            raise SourceUnavailable(
                f"cannot open the video stream: {_brief(str(exc))}"
            ) from exc
        if not probe.video:
            container.close()
            raise NoSuchStream("the resolved stream has no video")

        audio_container: InputContainer | None = None
        if audio and audio != video:
            try:
                _, audio_container = PyAVSource.probe_open(audio)
            except Exception as exc:
                container.close()
                raise SourceUnavailable(
                    f"cannot open the audio stream: {_brief(str(exc))}"
                ) from exc

        return Opened(
            probe=probe,
            video=video,
            audio=audio,
            container=container,
            audio_container=audio_container,
            title=title,
        )
