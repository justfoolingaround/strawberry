"""YouTube's own JSON interface, for the quick questions.

What a video is called, how long it runs, and what a playlist holds are each one
small request to the endpoints YouTube's pages use themselves, answered in a
couple of hundred milliseconds. Resolving a *stream* is a different and far
slower job (yt-dlp's), so names and lengths come from here and playback from
there.

Everything here is best effort: an answer it does not understand is `None`, and
the caller asks yt-dlp instead. Nothing about this may make a link fail.
"""

from collections.abc import Iterator, Mapping
from typing import Annotated, Final, cast
from urllib.parse import parse_qs, urlparse

import aiohttp
from pydantic import BaseModel, BeforeValidator, ValidationError

from strawberry.common.logs import get_logger
from strawberry.common.models import Frozen
from strawberry.core.media.source.resolve.constants import PLAYLIST_LIMIT
from strawberry.core.media.source.resolve.listing import ListedVideo, Listing

logger = get_logger("sources.innertube")

BASE_URL: Final = "https://www.youtube.com"
API_KEY: Final = "AIzaSyAO_FJ2SlqU8Q4STEHLGCilw_Y9_11qcW8"
"""The key YouTube's own web player sends; it is public."""

SECONDS_PER_MINUTE: Final = 60

USER_AGENT: Final = "Mozilla/5.0"

VIDEO_HOSTS: Final = frozenset(
    {"youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com"}
)
SHORT_HOST: Final = "youtu.be"
VIDEO_PATH_PREFIXES: Final = ("/shorts/", "/live/", "/embed/", "/v/")
PLAYLIST_ID_PREFIXES: Final = ("PL", "UU", "OLAK5uy")
"""The playlists `browse` lists; mixes ("RD...") and the like are yt-dlp's."""

WEB_CLIENT: Final = {
    "clientName": "WEB",
    "clientVersion": "2.20260101.00.00",
    "hl": "en",
}
PLAYER_CLIENTS: Final = (
    {
        "clientName": "IOS",
        "clientVersion": "20.10.4",
        "deviceModel": "iPhone16,2",
        "hl": "en",
    },
    {
        "clientName": "ANDROID",
        "clientVersion": "20.10.38",
        "androidSdkVersion": 30,
        "hl": "en",
    },
    WEB_CLIENT,
)
"""Asked in turn: each says who is asking, and some are refused for a given
video where another is not."""


def video_id_of(url: str) -> str | None:
    """The video a YouTube link points at, or None for any other link."""
    parts = urlparse(url)
    host = (parts.hostname or "").lower()
    if host == SHORT_HOST:
        found = parts.path.strip("/").split("/")[0]
    elif host in VIDEO_HOSTS:
        if parts.path.rstrip("/") == "/watch":
            found = parse_qs(parts.query).get("v", [""])[0]
        else:
            found = next(
                (
                    parts.path.removeprefix(prefix).split("/")[0]
                    for prefix in VIDEO_PATH_PREFIXES
                    if parts.path.startswith(prefix)
                ),
                "",
            )
    else:
        return None
    return found if _is_video_id(found) else None


def playlist_id_of(url: str) -> str | None:
    """The playlist a YouTube link names, when `browse` can list it."""
    parts = urlparse(url)
    if (parts.hostname or "").lower() not in VIDEO_HOSTS:
        return None
    found = parse_qs(parts.query).get("list", [""])[0]
    return found if found.startswith(PLAYLIST_ID_PREFIXES) else None


VIDEO_ID_LENGTH: Final = 11


def _is_video_id(text: str) -> bool:
    return len(text) == VIDEO_ID_LENGTH and all(c.isalnum() or c in "-_" for c in text)


def _seconds_of(text: str) -> float | None:
    """`3:59:59` or `4:07` as seconds."""
    try:
        numbers = [int(piece) for piece in text.split(":")]
    except ValueError:
        return None
    seconds = 0
    for number in numbers:
        seconds = seconds * SECONDS_PER_MINUTE + number
    return float(seconds)


def _number_or_nothing(value: object) -> object:
    if isinstance(value, str) and value.isdigit():
        return int(value)
    return value if isinstance(value, int) else None


class VideoFacts(Frozen):
    title: str
    duration: float | None = None
    channel: str | None = None


class _Details(BaseModel):
    title: str
    lengthSeconds: Annotated[int | None, BeforeValidator(_number_or_nothing)] = None
    author: str | None = None


class _PlayerAnswer(BaseModel):
    videoDetails: _Details | None = None


def _walk(node: object) -> Iterator[tuple[str, object]]:
    """Every key and value, at any depth, of decoded JSON."""
    if isinstance(node, dict):
        for key, value in cast("dict[str, object]", node).items():
            yield key, value
            yield from _walk(value)
    elif isinstance(node, list):
        for value in cast("list[object]", node):
            yield from _walk(value)


def _first(node: object, key: str) -> object:
    return next((value for name, value in _walk(node) if name == key), None)


def _all(node: object, key: str) -> list[object]:
    return [value for name, value in _walk(node) if name == key]


def _text(node: object) -> str | None:
    return node if isinstance(node, str) and node else None


def _table(node: object) -> Mapping[str, object]:
    return cast("Mapping[str, object]", node) if isinstance(node, dict) else {}


class InnerTube:
    """Asks YouTube's JSON interface; one session, kept for the life of the app."""

    def __init__(
        self, session: aiohttp.ClientSession, base_url: str = BASE_URL
    ) -> None:
        self._session: aiohttp.ClientSession = session
        self._base: str = base_url

    async def _post(self, path: str, body: Mapping[str, object]) -> object:
        async with self._session.post(
            f"{self._base}/youtubei/v1/{path}",
            params={"key": API_KEY, "prettyPrint": "false"},
            headers={"User-Agent": USER_AGENT},
            json=body,
        ) as response:
            response.raise_for_status()
            return cast("object", await response.json(content_type=None))

    async def video(self, video_id: str) -> VideoFacts | None:
        """The title, length and channel of a video, or None if nobody says."""
        for client in PLAYER_CLIENTS:
            try:
                answer = _PlayerAnswer.model_validate(
                    await self._post(
                        "player", {"context": {"client": client}, "videoId": video_id}
                    )
                )
            except (aiohttp.ClientError, ValueError, ValidationError) as exc:
                logger.debug(
                    "{} gave no details for {}: {!r}",
                    client["clientName"],
                    video_id,
                    exc,
                )
                continue
            if answer.videoDetails is not None:
                details = answer.videoDetails
                return VideoFacts(
                    title=details.title,
                    duration=float(details.lengthSeconds)
                    if details.lengthSeconds
                    else None,
                    channel=details.author,
                )
        return None

    async def playlist(
        self, playlist_id: str, *, limit: int = PLAYLIST_LIMIT
    ) -> Listing | None:
        """The first `limit` videos of a playlist, or None if it cannot be read."""
        videos: list[ListedVideo] = []
        title: str | None = None
        body: dict[str, object] = {
            "context": {"client": WEB_CLIENT},
            "browseId": f"VL{playlist_id}",
        }
        try:
            while len(videos) <= limit:
                answer = await self._post("browse", body)
                title = title or _text(
                    _table(_first(answer, "playlistMetadataRenderer")).get("title")
                )
                videos.extend(_listed(answer))
                token = _text(_first(_first(answer, "continuationCommand"), "token"))
                if token is None:
                    break
                body = {"context": {"client": WEB_CLIENT}, "continuation": token}
        except (aiohttp.ClientError, ValueError) as exc:
            logger.debug("no playlist {} from the web client: {!r}", playlist_id, exc)
            return None
        if not videos:
            return None
        return Listing(
            title=title, videos=tuple(videos[:limit]), truncated=len(videos) > limit
        )


def _listed(answer: object) -> list[ListedVideo]:
    """The videos of one page of a playlist answer."""
    listed: list[ListedVideo] = []
    for lockup in _all(answer, "lockupViewModel"):
        table = _table(lockup)
        if table.get("contentType") != "LOCKUP_CONTENT_TYPE_VIDEO":
            continue
        video_id = _text(table.get("contentId"))
        if video_id is None:
            continue
        badge = _text(_first(_first(lockup, "thumbnailBadgeViewModel"), "text"))
        listed.append(
            ListedVideo(
                url=f"{BASE_URL}/watch?v={video_id}",
                title=_text(
                    _first(_first(lockup, "lockupMetadataViewModel"), "content")
                ),
                duration=_seconds_of(badge) if badge else None,
            )
        )
    return listed
