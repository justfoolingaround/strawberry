"""A source that yt-dlp resolves to direct URLs.

yt-dlp hands out URLs that 403 or have already expired, and the failure only
shows when something opens them - so a resolve is proved by opening it, and one
that will not open is retried with a *fresh* resolve, because the same URL never
starts working.
"""

import re
import shutil
import subprocess
import time
from typing import Annotated, ClassVar, override
from urllib.parse import parse_qs, urlparse

from av.container import InputContainer
from pydantic import (
    BaseModel,
    BeforeValidator,
    Field,
    JsonValue,
    ValidationError,
)

from strawberry.common.logs import get_logger
from strawberry.common.models import Frozen
from strawberry.core.media.source.pyav_source import PyAVSource
from strawberry.core.media.source.resolve.constants import (
    HIGHEST,
    PLAYLIST_LIMIT,
    RESOLVE_TIMEOUT_SECONDS,
    URL,
)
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


class ListedVideo(Frozen):
    """One video of a listing: where its page is, and what it is called."""

    url: str
    title: str | None = None
    duration: float | None = None


class Listing(Frozen):
    title: str | None
    videos: tuple[ListedVideo, ...]
    truncated: Annotated[
        bool,
        Field(description="the playlist had more than `limit`; these are the first"),
    ] = False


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
    if not shutil.which("yt-dlp"):
        raise ResolveFailed(
            "yt-dlp is not installed or not on PATH (pip install yt-dlp)"
        )
    proc = subprocess.run(
        [
            "yt-dlp",
            "--yes-playlist" if playlist else "--no-playlist",
            "--flat-playlist",
            "--dump-single-json",
            "--no-warnings",
            "--playlist-end",
            str(limit + 1),
            "--",
            url,
        ],
        capture_output=True,
        timeout=RESOLVE_TIMEOUT_SECONDS,
    )
    if proc.returncode != 0:
        raise ResolveFailed(_reason(proc.stderr.decode("utf-8", "replace")))
    try:
        flat = FlatListing.model_validate_json(proc.stdout.decode("utf-8", "replace"))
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
        if not shutil.which("yt-dlp"):
            raise ResolveFailed(
                "yt-dlp is not installed or not on PATH (pip install yt-dlp)"
            )

        proc = subprocess.run(
            [
                "yt-dlp",
                "--no-playlist",
                "--no-warnings",
                "--print",
                "title",
                "--print",
                "urls",
                "--format",
                format_for(max_height),
                "--",
                query,
            ],
            capture_output=True,
            timeout=RESOLVE_TIMEOUT_SECONDS,
        )
        if proc.returncode != 0:
            raise ResolveFailed(_reason(proc.stderr.decode("utf-8", "replace")))

        lines = [
            line.strip()
            for line in proc.stdout.decode("utf-8", "replace").splitlines()
            if line.strip()
        ]
        urls = [line for line in lines if line.startswith(("http://", "https://"))]
        if not urls:
            return None

        media = {"video": urls[0]}
        if len(urls) > 1:
            media["audio"] = urls[1]
        title = next((line for line in lines if line not in urls), None)
        if title:
            media["title"] = title
        return media

    @override
    def acquire(self) -> Opened:
        """Resolve and prove it opens, retrying with a fresh resolve."""
        last = "unknown"
        for attempt in range(1, self.ATTEMPTS + 1):
            try:
                return self._acquire_once()
            except NoSuchStream:
                raise
            except SourceUnavailable as exc:
                last = str(exc)
                if attempt < self.ATTEMPTS:
                    logger.warning(
                        "yt-dlp gave a stream that will not open ({}); "
                        + "resolving again in {:.0f}s ({}/{})",
                        last,
                        self.RETRY_SECONDS,
                        attempt,
                        self.ATTEMPTS,
                    )
                    time.sleep(self.RETRY_SECONDS)

        raise SourceUnavailable(
            f"yt-dlp gave {self.ATTEMPTS} streams for {self.query!r} and none "
            + f"would open - last error: {last}"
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
