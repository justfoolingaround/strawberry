"""YouTube: searching it, naming its videos and listing its playlists."""

import asyncio
from typing import final, override
from urllib.parse import parse_qs, urlsplit

import aiohttp

from strawberry_remote.common.logs import get_logger
from strawberry_remote.ext.api import (
    ExtensionError,
    ExtensionSettings,
    Host,
    ListedVideo,
    Listing,
    MediaInfo,
    SearchHit,
    SourceExtension,
    Streams,
)
from strawberry_remote.ext.youtube.constants import (
    QUICK_REQUEST_SECONDS,
    SEARCH_KEY,
    THUMBNAIL,
    WATCH_URL,
)
from strawberry_remote.ext.youtube.innertube import (
    InnerTube,
    playlist_id_of,
    video_id_of,
)
from strawberry_remote.ext.youtube.settings import YouTubeSettings
from strawberry_remote.ext.yt_dlp.extension import YtDlp

logger = get_logger("ext.youtube")


@final
class YouTubeExtension(SourceExtension):
    """YouTube metadata and recommendations with yt-dlp playback."""

    def __init__(self, innertube: InnerTube | None = None) -> None:
        self._yt_dlp: YtDlp | None = None
        self._innertube: InnerTube | None = innertube
        self._session: aiohttp.ClientSession | None = None
        self._settings: YouTubeSettings = YouTubeSettings()

    @override
    def configure(self, settings: ExtensionSettings) -> None:
        if isinstance(settings, YouTubeSettings):
            self._settings = settings

    @override
    def attach(self, host: Host) -> None:
        """Acquire the services needed for playback."""
        self._yt_dlp = host.service("yt-dlp", YtDlp)

    @override
    async def close(self) -> None:
        """Release resources held for playback."""
        if self._session is not None:
            await self._session.close()
            self._session = None
            self._innertube = None
            logger.debug("YouTube session closed")

    def _quick(self) -> InnerTube:
        if self._innertube is None:
            self._session = aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=QUICK_REQUEST_SECONDS)
            )
            self._innertube = InnerTube(self._session)
            logger.debug("YouTube session opened")
        return self._innertube

    def _service(self) -> YtDlp:
        if self._yt_dlp is None:
            raise ExtensionError("YouTube was used before it was attached")
        return self._yt_dlp

    @override
    def ytdlp_url(self, url: str) -> str | None:
        """Return the address to pass to yt-dlp."""
        return url

    @override
    async def streams(self, url: str, *, max_height: int) -> Streams | None:
        """Playback addresses within the requested height; a video known not to be
        live skips the lookup's live-only steps."""
        service = self._service()
        if await self._finished(url):
            try:
                return await asyncio.to_thread(
                    service.streams, url, max_height=max_height, finished=True
                )
            except ExtensionError as exc:
                logger.warning(
                    "the quick lookup failed ({}); looking again in full", exc
                )
        return await asyncio.to_thread(service.streams, url, max_height=max_height)

    async def _finished(self, url: str) -> bool:
        """The link is to a video YouTube says is not on the air or scheduled."""
        video = video_id_of(url)
        if video is None or not self._settings.quick_lookup:
            return False
        try:
            facts = await self._quick().video(video)
        except (aiohttp.ClientError, TimeoutError) as exc:
            logger.debug("no quick facts before the lookup: {}", type(exc).__name__)
            return False
        return facts is not None and not facts.live

    @override
    def multiple(self, url: str) -> bool:
        """Decide from the address alone whether it names several items."""
        return self._service().is_playlist(url)

    @override
    async def peek(self, url: str) -> MediaInfo | None:
        """Return immediately available facts without a slow lookup."""
        video = video_id_of(url)
        return None if video is None else await self._quick_facts(video)

    @override
    async def metadata(self, url: str) -> MediaInfo | None:
        """Look up details for a single item."""
        video = video_id_of(url)
        facts = None if video is None else await self._quick_facts(video)
        return facts if facts is not None else await self._service().metadata(url)

    @override
    async def following(self, url: str) -> ListedVideo | None:
        """Offer one standalone autoplay link or None at the end."""
        video = video_id_of(url)
        if video is None or "list" in parse_qs(urlsplit(url).query):
            return None
        try:
            return await self._quick().up_next(video)
        except (aiohttp.ClientError, TimeoutError) as exc:
            raise ExtensionError(f"YouTube did not answer: {exc}") from exc

    async def _quick_facts(self, video: str) -> MediaInfo | None:
        try:
            facts = await self._quick().video(video)
        except (aiohttp.ClientError, TimeoutError) as exc:
            raise ExtensionError(f"YouTube did not answer: {exc}") from exc
        if facts is None:
            return None
        return MediaInfo(
            title=facts.title,
            duration=facts.duration,
            channel=facts.channel,
            thumbnail=THUMBNAIL.format(video),
        )

    @override
    async def listing(self, url: str, *, limit: int) -> Listing | None:
        """List up to the requested number of independently playable items."""
        playlist = playlist_id_of(url)
        if playlist is None:
            return await asyncio.to_thread(
                self._service().listing, url, limit=limit, playlist=False
            )
        try:
            quick = await self._quick().playlist(playlist, limit=limit)
        except (aiohttp.ClientError, TimeoutError):
            logger.warning("YouTube playlist lookup failed, trying yt-dlp")
            quick = None
        if quick is not None:
            return quick
        return await asyncio.to_thread(self._service().listing, url, limit=limit)

    @override
    async def search(self, query: str, *, limit: int) -> list[SearchHit]:
        """Return the first matching videos in source order."""
        found = await self._service().asearch(
            SEARCH_KEY, query, limit=limit, watch_url=WATCH_URL
        )
        return [
            SearchHit(
                source=self.id,
                url=f.url,
                title=f.title,
                channel=f.channel,
                duration=f.duration,
                live=f.live,
                thumbnail=f.thumbnail,
            )
            for f in found
        ]
