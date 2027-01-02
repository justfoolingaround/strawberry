"""Resolve fallback web pages through yt-dlp."""

import asyncio
from typing import final, override

from strawberry_remote.ext.api import (
    ExtensionError,
    Host,
    Listing,
    MediaInfo,
    SourceExtension,
    Streams,
)
from strawberry_remote.ext.yt_dlp.extension import YtDlp


@final
class WebExtension(SourceExtension):
    """Resolve otherwise unclaimed web pages through yt-dlp."""

    def __init__(self) -> None:
        self._yt_dlp: YtDlp | None = None

    @override
    def attach(self, host: Host) -> None:
        """Acquire the services needed for playback."""
        self._yt_dlp = host.service("yt-dlp", YtDlp)

    def _service(self) -> YtDlp:
        if self._yt_dlp is None:
            raise ExtensionError("web pages were used before they were attached")
        return self._yt_dlp

    @override
    def ytdlp_url(self, url: str) -> str | None:
        """Return the address to pass to yt-dlp."""
        return url

    @override
    async def streams(self, url: str, *, max_height: int) -> Streams | None:
        """Return playback addresses respecting the requested height."""
        return await asyncio.to_thread(
            self._service().streams, url, max_height=max_height
        )

    @override
    async def metadata(self, url: str) -> MediaInfo | None:
        """Look up details for a single item."""
        return await self._service().metadata(url)

    @override
    def multiple(self, url: str) -> bool:
        """Decide from the address alone whether it names several items."""
        return self._service().is_playlist(url)

    @override
    async def listing(self, url: str, *, limit: int) -> Listing | None:
        """List up to the requested number of independently playable items."""
        return await asyncio.to_thread(self._service().listing, url, limit=limit)
