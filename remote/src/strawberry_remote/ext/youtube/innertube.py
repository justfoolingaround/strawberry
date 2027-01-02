"""YouTube's own JSON interface, for the quick questions."""

from collections.abc import Mapping
from time import monotonic
from typing import Annotated, final
from urllib.parse import parse_qs, urlparse

import aiohttp
from cachetools import TTLCache
from pydantic import BaseModel, BeforeValidator, JsonValue, TypeAdapter, ValidationError

from strawberry_remote.common.jsontree import (
    all_values,
    first_value,
    table_or_empty,
    walk_items,
)
from strawberry_remote.common.logs import get_logger
from strawberry_remote.common.models import Frozen
from strawberry_remote.common.tolerant import text_or_none, whole_number_or_none
from strawberry_remote.core.media.source.resolve.constants import PLAYLIST_LIMIT
from strawberry_remote.ext.api import ListedVideo, Listing
from strawberry_remote.ext.youtube.constants import (
    API_KEY,
    BASE_URL,
    FACTS_KEEP_SECONDS,
    FACTS_KEPT,
    PLAYER_CLIENTS,
    PLAYLIST_ID_PREFIXES,
    SECONDS_PER_MINUTE,
    SHORT_HOST,
    SKIP_ENDPOINTS,
    SKIP_FLAGS,
    SKIP_PATHS,
    SKIP_STYLES,
    USER_AGENT,
    VIDEO_HOSTS,
    VIDEO_ID_LENGTH,
    VIDEO_PATH_PREFIXES,
    WATCH_URL,
    WEB_CLIENT,
)

logger = get_logger("sources.innertube")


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


def _is_video_id(text: str) -> bool:
    return len(text) == VIDEO_ID_LENGTH and all(c.isalnum() or c in "-_" for c in text)


def _seconds_of(text: str) -> float | None:
    """`3:59:59` or `4:07` as seconds."""
    try:
        numbers = [int(piece) for piece in text.split(":")]
    except ValueError:
        logger.debug("thumbnail badge is not a duration")
        return None
    seconds = 0
    for number in numbers:
        seconds = seconds * SECONDS_PER_MINUTE + number
    return float(seconds)


class VideoFacts(Frozen):
    """Video details available from the player response."""

    title: str
    duration: float | None = None
    channel: str | None = None
    live: bool = False
    """On the air or scheduled: its picture comes only as HLS."""


class _Details(BaseModel):
    title: str
    lengthSeconds: Annotated[int | None, BeforeValidator(whole_number_or_none)] = None
    author: str | None = None
    isLive: bool = False
    isUpcoming: bool = False


class _PlayerAnswer(BaseModel):
    videoDetails: _Details | None = None


def _excluded(node: JsonValue) -> bool:
    for key, value in walk_items(node):
        if key in SKIP_FLAGS and value is True:
            return True
        if key in SKIP_ENDPOINTS:
            return True
        if key in ("style", "webPageType") and value in SKIP_STYLES:
            return True
        if key == "url" and isinstance(value, str) and value.startswith(SKIP_PATHS):
            return True
    return False


@final
class InnerTube:
    """Asks YouTube's JSON interface; one session, kept for the life of the app."""

    def __init__(
        self, session: aiohttp.ClientSession, base_url: str = BASE_URL
    ) -> None:
        self._session: aiohttp.ClientSession = session
        self._base: str = base_url
        self._json: TypeAdapter[JsonValue] = TypeAdapter(JsonValue)
        self._facts: TTLCache[str, VideoFacts] = TTLCache(
            FACTS_KEPT, FACTS_KEEP_SECONDS
        )

    async def _post(self, path: str, body: Mapping[str, object]) -> JsonValue:
        started = monotonic()
        async with self._session.post(
            f"{self._base}/youtubei/v1/{path}",
            params={"key": API_KEY, "prettyPrint": "false"},
            headers={"User-Agent": USER_AGENT},
            json=body,
        ) as response:
            response.raise_for_status()
            answer = self._json.validate_python(await response.json(content_type=None))
            logger.debug("YouTube {} answered in {:.3f}s", path, monotonic() - started)
            return answer

    async def video(self, video_id: str) -> VideoFacts | None:
        """The title, length and channel of a video, or None if nobody says; kept a
        few minutes, as a link is named when queued and again when played."""
        kept = self._facts.get(video_id)
        if kept is not None:
            return kept
        facts = await self._video(video_id)
        if facts is not None:
            self._facts[video_id] = facts
        return facts

    async def _video(self, video_id: str) -> VideoFacts | None:
        for client in PLAYER_CLIENTS:
            try:
                answer = _PlayerAnswer.model_validate(
                    await self._post(
                        "player", {"context": {"client": client}, "videoId": video_id}
                    )
                )
            except (
                aiohttp.ClientError,
                TimeoutError,
                ValueError,
                ValidationError,
            ) as exc:
                logger.debug(
                    "{} gave no details for {}: {!r}",
                    client["clientName"],
                    video_id,
                    type(exc).__name__,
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
                    live=details.isLive or details.isUpcoming,
                )
        return None

    async def up_next(self, video_id: str) -> ListedVideo | None:
        """The video YouTube would play after this one, or None."""
        try:
            answer = await self._post(
                "next", {"context": {"client": WEB_CLIENT}, "videoId": video_id}
            )
        except (aiohttp.ClientError, TimeoutError, ValueError) as exc:
            logger.debug(
                "no up-next for {} from the web client: {!r}",
                video_id,
                type(exc).__name__,
            )
            return None
        for chosen in all_values(answer, "autoplayVideo"):
            next_id = text_or_none(
                first_value(first_value(chosen, "watchEndpoint"), "videoId")
            )
            if next_id is None or next_id == video_id or not _is_video_id(next_id):
                continue
            overlay = first_value(answer, "playerOverlayAutoplayRenderer")
            if _excluded(chosen) or _excluded(overlay):
                continue
            title = text_or_none(
                table_or_empty(table_or_empty(overlay).get("videoTitle")).get(
                    "simpleText"
                )
            )
            return ListedVideo(url=WATCH_URL.format(next_id), title=title)
        return None

    async def playlist(
        self, playlist_id: str, *, limit: int = PLAYLIST_LIMIT
    ) -> Listing | None:
        """The first `limit` videos of a playlist, or None if it cannot be read."""
        tokens: set[str] = set()
        videos: list[ListedVideo] = []
        title: str | None = None
        body: dict[str, object] = {
            "context": {"client": WEB_CLIENT},
            "browseId": f"VL{playlist_id}",
        }
        try:
            while len(videos) <= limit:
                answer = await self._post("browse", body)
                title = title or text_or_none(
                    table_or_empty(first_value(answer, "playlistMetadataRenderer")).get(
                        "title"
                    )
                )
                videos.extend(_listed(answer))
                token = text_or_none(
                    first_value(first_value(answer, "continuationCommand"), "token")
                )
                if token is None:
                    break
                if token in tokens:
                    logger.warning("YouTube repeated a playlist continuation")
                    break
                tokens.add(token)
                body = {"context": {"client": WEB_CLIENT}, "continuation": token}
        except (aiohttp.ClientError, TimeoutError, ValueError) as exc:
            logger.debug(
                "no playlist from the web client: {!r}",
                type(exc).__name__,
            )
            return None
        if not videos:
            return None
        return Listing(
            title=title, videos=tuple(videos[:limit]), truncated=len(videos) > limit
        )


def _listed(answer: JsonValue) -> list[ListedVideo]:
    """The videos of one page of a playlist answer."""
    listed: list[ListedVideo] = []
    for lockup in all_values(answer, "lockupViewModel"):
        table = table_or_empty(lockup)
        if table.get("contentType") != "LOCKUP_CONTENT_TYPE_VIDEO":
            continue
        video_id = text_or_none(table.get("contentId"))
        if video_id is None:
            continue
        badge = text_or_none(
            first_value(first_value(lockup, "thumbnailBadgeViewModel"), "text")
        )
        listed.append(
            ListedVideo(
                url=WATCH_URL.format(video_id),
                title=text_or_none(
                    first_value(
                        first_value(lockup, "lockupMetadataViewModel"), "content"
                    )
                ),
                duration=_seconds_of(badge) if badge else None,
            )
        )
    return listed
