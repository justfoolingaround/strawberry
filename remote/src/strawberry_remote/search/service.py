"""Looking for something to play, in whichever extensions can be searched."""

from http import HTTPStatus
from typing import Final
from urllib.parse import quote

import aiohttp
from yarl import URL

from strawberry_remote.common.logs import get_logger
from strawberry_remote.errors import CommandError
from strawberry_remote.ext.api import ExtensionError, SearchHit
from strawberry_remote.ext.registry import Extensions, Report, load_extensions
from strawberry_remote.models import SearchSourceOut

__all__ = ["DEFAULT_LIMIT", "MAX_LIMIT", "Report", "Search", "SearchHit"]

logger = get_logger("search")

DEFAULT_LIMIT: Final = 12
MAX_LIMIT: Final = 25

PICTURE_PATH: Final = "api/picture"
"""Where the web remote serves thumbnails that need a referer, relative to its page."""

PICTURE_BYTES: Final = 2 * 1024 * 1024
"""The largest thumbnail passed on."""

PICTURE_SECONDS: Final = 15.0
"""How long a thumbnail may take."""


class Search:
    """Searches through the extensions that offer it."""

    def __init__(self, extensions: Extensions | None = None) -> None:
        self._extensions: Extensions = (
            load_extensions() if extensions is None else extensions
        )

    def report(self) -> list[Report]:
        """Every extension found, and whether it loaded."""
        return self._extensions.report()

    def sources(self) -> list[SearchSourceOut]:
        return [
            SearchSourceOut(
                id=s.id, label=s.name, hint=s.hint, adult=s.adult, icon=s.icon
            )
            for s in self._extensions.searchable()
        ]

    async def find(
        self, name: str, query: str, limit: int = DEFAULT_LIMIT
    ) -> list[SearchHit]:
        """What the extension called `name` finds for `query`, best first."""
        known = {s.id: s for s in self._extensions.searchable()}
        source = known.get(name)
        if source is None:
            raise CommandError(f"cannot search {name}", HTTPStatus.NOT_FOUND)
        text = query.strip()
        if not text:
            raise CommandError("nothing to search for", HTTPStatus.UNPROCESSABLE_ENTITY)
        try:
            hits = await self._extensions.search(
                name, text, limit=max(1, min(limit, MAX_LIMIT))
            )
        except ExtensionError as exc:
            logger.warning("{} search failed: {}", name, exc)
            raise CommandError(
                f"{source.name} did not answer the search: {exc}",
                HTTPStatus.BAD_GATEWAY,
            ) from None
        logger.info(
            "{} search found {} for a {}-character query", name, len(hits), len(text)
        )
        return [
            hit.model_copy(
                update={"adult": source.adult, "thumbnail": self._shown(hit.thumbnail)}
            )
            for hit in hits
        ]

    def _shown(self, thumbnail: str | None) -> str | None:
        """A thumbnail the browser could not fetch itself goes through `picture`."""
        if thumbnail and self._extensions.referer_for_picture(thumbnail):
            return f"{PICTURE_PATH}?url={quote(thumbnail, safe='')}"
        return thumbnail

    async def picture(self, url: str) -> tuple[bytes, str]:
        """A thumbnail from a host that wants a referer, and its content type."""
        referer = self._extensions.referer_for_picture(url)
        if referer is None:
            raise CommandError("not a thumbnail of a source", HTTPStatus.NOT_FOUND)
        timeout = aiohttp.ClientTimeout(total=PICTURE_SECONDS)
        try:
            async with (
                aiohttp.ClientSession(timeout=timeout) as http,
                http.get(URL(url, encoded=True), headers={"Referer": referer}) as reply,
            ):
                body = await _whole(reply.content)
                kind = reply.content_type
                status = reply.status
        except (aiohttp.ClientError, TimeoutError):
            raise CommandError(
                "the picture did not load", HTTPStatus.BAD_GATEWAY
            ) from None
        if (
            status != HTTPStatus.OK
            or len(body) > PICTURE_BYTES
            or not kind.startswith("image/")
        ):
            raise CommandError("the picture did not load", HTTPStatus.BAD_GATEWAY)
        return body, kind

    async def close(self) -> None:
        await self._extensions.close()


async def _whole(content: aiohttp.StreamReader) -> bytes:
    """Every byte of a body, or just past `PICTURE_BYTES` when it is bigger."""
    body = bytearray()
    async for piece in content.iter_any():
        body += piece
        if len(body) > PICTURE_BYTES:
            break
    return bytes(body)
