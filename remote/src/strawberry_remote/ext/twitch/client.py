"""Signed-out Twitch web queries: sends persisted operations, reads tolerant answers.

Only the `Client-Id` header is sent. When Twitch asks for a browser check the
person is told so; nothing here tries to answer one.
"""

import random
import time
from collections.abc import Sequence
from http import HTTPStatus
from urllib.parse import urlencode

import aiohttp
from pydantic import BaseModel, TypeAdapter, ValidationError

from strawberry_remote.common.logs import get_logger
from strawberry_remote.ext.api import ExtensionError
from strawberry_remote.ext.twitch import operations
from strawberry_remote.ext.twitch.constants import (
    CHECK,
    CLIENT_ID,
    FAILED,
    INCOMPLETE,
    INTEGRITY_WORDS,
    LOG_EXCERPT,
    OFFLINE,
    PLAYER_ORIGIN,
    PLAYER_TYPE,
    RANDOM_RANGE,
    REFUSED_STATUSES,
    REQUEST_TIMEOUT_SECONDS,
    STALE,
    STALE_WORD,
    TOKEN_PLATFORM,
    UNEXPECTED,
    UNREACHABLE,
    USHER_QUERY,
    USHER_URL,
)
from strawberry_remote.ext.twitch.links import Collection
from strawberry_remote.ext.twitch.models import Data

_PLAYER_HEADERS = {"Referer": PLAYER_ORIGIN, "Origin": PLAYER_ORIGIN}


class _Token(BaseModel):
    value: str
    signature: str


class _TokenData(BaseModel):
    streamPlaybackAccessToken: _Token | None = None


class _TokenAnswer(BaseModel):
    data: _TokenData | None = None


_token_answer = TypeAdapter(_TokenAnswer)


logger = get_logger("ext.twitch")

type Answer = dict[str, object]
_batch: TypeAdapter[list[Answer] | Answer] = TypeAdapter(list[Answer] | Answer)


def _names(sent: Sequence[operations.Operation]) -> str:
    return ",".join(str(o["operationName"]) for o in sent)


def _challenged(answer: Answer) -> bool:
    extensions = answer.get("extensions")
    return isinstance(extensions, dict) and "challenge" in extensions


def _refuse(errors: object, names: str) -> None:
    """Turn what Twitch reported into a sentence for the person; never returns
    if `errors` holds anything."""
    if not errors:
        return
    message = str(errors).lower()
    if STALE_WORD in message:
        logger.warning("Twitch no longer knows a persisted query ({})", names)
        raise ExtensionError(STALE)
    if any(word in message for word in INTEGRITY_WORDS):
        logger.warning("Twitch asked for a browser check ({})", names)
        raise ExtensionError(CHECK)
    logger.warning("Twitch reported errors for {}: {}", names, message[:LOG_EXCERPT])
    raise ExtensionError(FAILED)


class Client:
    def __init__(self, base_url: str) -> None:
        self._url: str = f"{base_url}/gql"
        self._session: aiohttp.ClientSession | None = None

    async def close(self) -> None:
        if self._session:
            await self._session.close()
            self._session = None

    def _http(self) -> aiohttp.ClientSession:
        if self._session is None:
            self._session = aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=REQUEST_TIMEOUT_SECONDS),
                cookie_jar=aiohttp.DummyCookieJar(),
            )
        return self._session

    async def _request(self, *sent: operations.Operation) -> list[Data]:
        names = _names(sent)
        started = time.perf_counter()
        try:
            async with self._http().post(
                self._url,
                headers={"Client-Id": CLIENT_ID},
                json=sent,
                allow_redirects=False,
            ) as response:
                logger.debug(
                    "Twitch {} answered {} in {:.2f}s",
                    names,
                    response.status,
                    time.perf_counter() - started,
                )
                if response.status in REFUSED_STATUSES:
                    logger.warning("Twitch refused {} ({})", names, response.status)
                    raise ExtensionError(CHECK)
                return self._read(await response.read(), sent, names, response)
        except (aiohttp.ClientError, TimeoutError) as exc:
            logger.warning("Twitch did not answer {}: {!r}", names, exc)
            raise ExtensionError(UNREACHABLE) from exc

    @staticmethod
    def _read(
        payload: bytes,
        sent: Sequence[operations.Operation],
        names: str,
        response: aiohttp.ClientResponse,
    ) -> list[Data]:
        try:
            answers = _batch.validate_json(payload)
            if isinstance(answers, dict):
                _refuse(answers.get("errors"), names)
                raise ExtensionError(UNEXPECTED)
            if any(_challenged(answer) for answer in answers):
                logger.warning("Twitch sent a browser check for {}", names)
                raise ExtensionError(CHECK)
            _refuse([a["errors"] for a in answers if a.get("errors")], names)
            response.raise_for_status()
            if len(answers) != len(sent):
                raise ExtensionError(INCOMPLETE)
            return [Data.model_validate(a.get("data") or {}) for a in answers]
        except ValidationError as exc:
            logger.warning("Twitch gave {} in an unexpected shape: {}", names, exc)
            raise ExtensionError(UNEXPECTED) from exc

    async def _one(self, operation: operations.Operation) -> Data:
        return (await self._request(operation))[0]

    async def suggestions(self, query: str) -> Data:
        """Channel and category autocomplete."""
        return await self._one(operations.suggestions(query))

    async def search_results(self, query: str) -> Data:
        """The search results page; Twitch usually asks for a browser check."""
        return await self._one(operations.search_results(query))

    async def channel(self, login: str) -> tuple[Data, Data]:
        """Who the channel is and what it is streaming, in one round trip."""
        shell, metadata = await self._request(
            operations.channel_shell(login), operations.stream_metadata(login)
        )
        return shell, metadata

    async def recording(self, kind: str, key: str) -> Data:
        """A standalone video or clip."""
        return await self._one(
            operations.video_metadata(key)
            if kind == "video"
            else operations.clip_metadata(key)
        )

    async def page(
        self,
        kind: Collection,
        key: str,
        limit: int,
        cursor: str | None,
        *,
        period: str | None = None,
        recommendations: operations.Recommendations | None = None,
    ) -> Data:
        """One page of a channel's broadcasts, its top clips of `period`, or a
        category's live channels."""
        match kind:
            case "videos":
                return await self._one(operations.videos_page(key, limit, cursor))
            case "clips":
                return await self._one(operations.clips_page(key, period, cursor))
            case "category":
                return await self._one(
                    operations.category_page(
                        key,
                        recommendations or operations.Recommendations(),
                        limit,
                        cursor,
                    )
                )

    async def about(self, login: str) -> Data:
        """A channel's about panel: bio, followers, links, team."""
        return await self._one(operations.about(login))

    async def panels(self, channel_id: str) -> Data:
        """The panels under a channel's stream (needs the channel's numeric id)."""
        return await self._one(operations.panels(channel_id))

    async def schedule(
        self,
        login: str,
        *,
        start: str,
        end: str,
        first_weekday: operations.Weekday = "MONDAY",
        utc_offset_minutes: int = 0,
    ) -> Data:
        """A channel's schedule between two ISO-8601 instants."""
        return await self._one(
            operations.schedule(
                login,
                start=start,
                end=end,
                first_weekday=first_weekday,
                utc_offset_minutes=utc_offset_minutes,
            )
        )

    async def playlist(self, login: str) -> str:
        """The channel's live master playlist, asked for as the embedded player does."""
        signature, token = await self._playback_token(login)
        query = urlencode(
            {
                **USHER_QUERY,
                "p": random.randrange(RANDOM_RANGE),
                "sig": signature,
                "token": token,
            }
        )
        return await self._text(f"{USHER_URL.format(login=login)}?{query}")

    async def _playback_token(self, login: str) -> tuple[str, str]:
        sent = operations.persisted(
            "PlaybackAccessToken",
            isLive=True,
            login=login,
            isVod=False,
            vodID="",
            playerType=PLAYER_TYPE,
            platform=TOKEN_PLATFORM,
        )
        try:
            async with self._http().post(
                self._url,
                headers={"Client-Id": CLIENT_ID, **_PLAYER_HEADERS},
                json=sent,
                allow_redirects=False,
            ) as response:
                if response.status in REFUSED_STATUSES:
                    raise ExtensionError(CHECK)
                answer = _token_answer.validate_json(await response.read())
        except (aiohttp.ClientError, TimeoutError) as exc:
            logger.warning("Twitch did not answer PlaybackAccessToken: {!r}", exc)
            raise ExtensionError(UNREACHABLE) from exc
        except ValidationError as exc:
            raise ExtensionError(UNEXPECTED) from exc
        token = answer.data.streamPlaybackAccessToken if answer.data else None
        if token is None:
            logger.info("Twitch gave no live access token for the channel")
            raise ExtensionError(CHECK)
        return token.signature, token.value

    async def _text(self, address: str) -> str:
        try:
            async with self._http().get(
                address, headers=_PLAYER_HEADERS, allow_redirects=False
            ) as response:
                if response.status != HTTPStatus.OK:
                    logger.info("Twitch's usher answered {}", response.status)
                    raise ExtensionError(OFFLINE)
                return await response.text()
        except (aiohttp.ClientError, TimeoutError) as exc:
            logger.warning("Twitch's usher did not answer: {!r}", exc)
            raise ExtensionError(UNREACHABLE) from exc
