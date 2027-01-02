"""PornHub: search by reading the results page, everything else through yt-dlp."""

import asyncio
from http import HTTPStatus
from typing import final, override

import aiohttp
from yt_dlp.utils.networking import std_headers

from strawberry_remote.common.logs import get_logger
from strawberry_remote.ext.api import (
    ExtensionError,
    Host,
    Listing,
    MediaInfo,
    SearchHit,
    SourceExtension,
    Streams,
)
from strawberry_remote.ext.pornhub.constants import (
    AGE_COOKIES,
    REQUEST_SECONDS,
    SEARCH_URL,
)
from strawberry_remote.ext.pornhub.results import Result, parse_results
from strawberry_remote.ext.yt_dlp.extension import YtDlp

logger = get_logger("ext.pornhub")


@final
class PornHubExtension(SourceExtension):
    """What yt-dlp's PornHub extractors do, with a search that also has thumbnails."""

    def __init__(self) -> None:
        self._yt_dlp: YtDlp | None = None

    @override
    def attach(self, host: Host) -> None:
        self._yt_dlp = host.service("yt-dlp", YtDlp)

    def _service(self) -> YtDlp:
        if self._yt_dlp is None:
            raise ExtensionError("PornHub was used before it was attached")
        return self._yt_dlp

    @override
    def ytdlp_url(self, url: str) -> str | None:
        return url

    @override
    async def streams(self, url: str, *, max_height: int) -> Streams | None:
        return await asyncio.to_thread(
            self._service().streams, url, max_height=max_height
        )

    @override
    async def metadata(self, url: str) -> MediaInfo | None:
        return await self._service().metadata(url)

    @override
    def multiple(self, url: str) -> bool:
        return self._service().is_playlist(url)

    @override
    async def listing(self, url: str, *, limit: int) -> Listing | None:
        return await asyncio.to_thread(self._service().listing, url, limit=limit)

    @override
    async def search(self, query: str, *, limit: int) -> list[SearchHit]:
        results = await self._page(query)
        return [
            SearchHit(
                source=self.id,
                url=r.url,
                title=r.title,
                channel=r.channel,
                duration=r.duration,
                thumbnail=r.thumbnail,
            )
            for r in results[: max(limit, 0)]
        ]

    async def _page(self, query: str) -> list[Result]:
        """The first page of results, as a visitor who confirmed their age sees it."""
        timeout = aiohttp.ClientTimeout(total=REQUEST_SECONDS)
        try:
            async with aiohttp.ClientSession(
                timeout=timeout,
                headers=dict(std_headers),
                cookies=AGE_COOKIES,
            ) as http:
                async with http.get(SEARCH_URL, params={"search": query}) as reply:
                    if reply.status != HTTPStatus.OK:
                        raise ExtensionError(
                            f"the site answered {reply.status} to the search"
                        )
                    html = await reply.text()
        except (aiohttp.ClientError, TimeoutError) as exc:
            raise ExtensionError(f"the search could not be read: {exc}") from None
        found = parse_results(html)
        logger.info("search read {} results", len(found))
        return found
