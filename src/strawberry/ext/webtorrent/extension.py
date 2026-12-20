"""Torrents: listing a torrent's files and playing one while it downloads."""

from pathlib import PurePosixPath
from typing import final, override

from natsort import natsorted

from strawberry.common.logs import get_logger
from strawberry.core.media.subtitles.tracks import (
    is_forced,
    language_of,
    match_sidecars,
)
from strawberry.ext.api import (
    ExtensionError,
    Host,
    ListedVideo,
    Listing,
    MediaInfo,
    SourceExtension,
    Streams,
    SubtitleLink,
)
from strawberry.ext.webtorrent import links
from strawberry.ext.webtorrent.constants import (
    INSTALL_HINT,
    METADATA_SECONDS,
    SUBTITLE_LIMIT,
)
from strawberry.ext.webtorrent.engines import (
    EngineError,
    TorrentEngine,
    TorrentFile,
    TorrentInfo,
)
from strawberry.ext.webtorrent.engines.webtorrent import WebTorrentEngine

logger = get_logger("ext.webtorrent")


@final
class TorrentExtension(SourceExtension):
    """List and stream media files from a torrent."""

    def __init__(self, engine: TorrentEngine | None = None) -> None:
        self._engine: TorrentEngine | None = engine

    @override
    def attach(self, host: Host) -> None:
        """Acquire the services needed for playback."""
        if self._engine is None:
            self._engine = WebTorrentEngine.discover()
        if self._engine is None:
            raise ExtensionError(INSTALL_HINT)

    @override
    async def close(self) -> None:
        """Release resources held for playback."""
        if self._engine is not None:
            await self._engine.close()

    async def _inspect(self, link: links.TorrentLink) -> TorrentInfo:
        assert self._engine is not None
        try:
            return await self._engine.inspect(link.base, timeout=METADATA_SECONDS)
        except EngineError as exc:
            raise ExtensionError(str(exc)) from None

    @staticmethod
    def _media(info: TorrentInfo, link: links.TorrentLink | None) -> list[TorrentFile]:
        files = [f for f in info.files if links.is_media(f)]
        if link is not None and link.select is not None:
            files = [f for f in files if f.index in link.select]
        return files

    @override
    def multiple(self, url: str) -> bool:
        """Decide from the address alone whether it names several items."""
        selection = links.parse(url).select
        return selection is None or len(selection) > 1

    @override
    async def peek(self, url: str) -> MediaInfo | None:
        """Return immediately available facts without a slow lookup."""
        link = links.parse(url)
        if link.select is not None or not link.name:
            return None
        return MediaInfo(title=link.name)

    @override
    async def listing(self, url: str, *, limit: int) -> Listing | None:
        """List up to the requested number of independently playable items."""
        link = links.parse(url)
        info = await self._inspect(link)
        media = self._media(info, link)
        many = len(media) > 1
        videos = tuple(
            ListedVideo(
                url=links.select_one(link.base, f.index),
                title=links.title_of(f),
            )
            for f in media[:limit]
        )
        return Listing(
            title=info.name if many else None,
            videos=videos,
            truncated=len(media) > limit,
        )

    @override
    async def following(self, url: str) -> ListedVideo | None:
        """Offer one standalone autoplay link or None at the end."""
        link = links.parse(url)
        if link.select is None or len(link.select) != 1:
            return None
        info = await self._inspect(link)
        media = natsorted(self._media(info, None), key=lambda f: f.path)
        here = next((i for i, f in enumerate(media) if f.index == link.select[0]), None)
        if here is None or here + 1 >= len(media):
            return None
        after = media[here + 1]
        return ListedVideo(
            url=links.select_one(link.base, after.index), title=links.title_of(after)
        )

    @override
    async def metadata(self, url: str) -> MediaInfo | None:
        """Look up details for a single item."""
        link = links.parse(url)
        info = await self._inspect(link)
        media = self._media(info, link)
        if link.select is not None and len(media) == 1:
            return MediaInfo(title=links.title_of(media[0]))
        return MediaInfo(title=info.name)

    @override
    async def streams(self, url: str, *, max_height: int) -> Streams | None:
        """Return playback addresses respecting the requested height."""
        assert self._engine is not None
        link = links.parse(url)
        info = await self._inspect(link)
        media = self._media(info, link)
        if not media:
            raise ExtensionError("the torrent has no video or audio files")
        chosen = (
            media[0] if link.select is not None else max(media, key=lambda f: f.size)
        )
        if link.select is None and len(media) > 1:
            logger.info("torrent has {} media files; playing the largest", len(media))
        try:
            address = await self._engine.stream_url(
                link.base, chosen.index, timeout=METADATA_SECONDS
            )
        except EngineError as exc:
            raise ExtensionError(str(exc)) from None
        sidecars = await self._sidecars(link.base, info, chosen)
        return Streams(video=address, title=links.title_of(chosen), subtitles=sidecars)

    async def _sidecars(
        self, base: str, info: TorrentInfo, media: TorrentFile
    ) -> tuple[SubtitleLink, ...]:
        """The subtitle files that belong to `media`, each with an address to read."""
        assert self._engine is not None
        by_path = {file.path: file for file in info.files}
        wanted = match_sidecars(media.path, by_path)[:SUBTITLE_LIMIT]
        found: list[SubtitleLink] = []
        for path in wanted:
            name = PurePosixPath(path).name
            try:
                address = await self._engine.stream_url(
                    base, by_path[path].index, timeout=METADATA_SECONDS
                )
            except EngineError as exc:
                logger.warning("no address for subtitle file {}: {}", name, exc)
                continue
            found.append(
                SubtitleLink(
                    url=address,
                    name=name,
                    language=language_of(name),
                    forced=is_forced(name),
                )
            )
        logger.debug("{} subtitle files for {}", len(found), media.path)
        return tuple(found)
