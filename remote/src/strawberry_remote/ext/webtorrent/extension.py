"""Torrents: listing a torrent's files and playing one while it downloads."""

import asyncio
from collections import OrderedDict
from pathlib import PurePosixPath
from typing import final, override

from natsort import natsorted

from strawberry_remote.common.logs import get_logger
from strawberry_remote.core.media.subtitles.tracks import (
    is_forced,
    language_of,
    match_sidecars,
)
from strawberry_remote.ext.api import (
    ExtensionError,
    Host,
    ListedVideo,
    Listing,
    MediaInfo,
    SourceExtension,
    Streams,
    SubtitleLink,
)
from strawberry_remote.ext.webtorrent import links
from strawberry_remote.ext.webtorrent.constants import (
    INSTALL_HINT,
    KEEP_STREAMED,
    METADATA_SECONDS,
    SUBTITLE_LIMIT,
)
from strawberry_remote.ext.webtorrent.engines import (
    EngineError,
    TorrentEngine,
    TorrentFile,
    TorrentInfo,
)
from strawberry_remote.ext.webtorrent.engines.webtorrent import WebTorrentEngine
from strawberry_remote.ext.webtorrent.privacy import scrub

logger = get_logger("ext.webtorrent")


@final
class TorrentExtension(SourceExtension):
    """List and stream media files from a torrent."""

    def __init__(self, engine: TorrentEngine | None = None) -> None:
        self._engine: TorrentEngine | None = engine
        # torrents held for playback, least recently streamed first, and the
        # item links (a file each) holding each one
        self._held: OrderedDict[str, set[str]] = OrderedDict()
        self._letting_go: set[asyncio.Task[None]] = set()
        # one request at a time per torrent: a late release never undoes a newer hold
        self._turns: dict[str, asyncio.Lock] = {}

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
        self._held.clear()
        if self._engine is not None:
            await self._engine.close()

    async def _inspect(self, link: links.TorrentLink) -> TorrentInfo:
        assert self._engine is not None
        try:
            return await self._engine.inspect(link.base, timeout=METADATA_SECONDS)
        except EngineError as exc:
            raise ExtensionError(scrub(str(exc))) from None

    @staticmethod
    def _media(info: TorrentInfo, link: links.TorrentLink | None) -> list[TorrentFile]:
        files = [f for f in info.files if links.is_media(f)]
        if link is not None and link.select is not None:
            chosen = frozenset(link.select)
            files = [f for f in files if f.index in chosen]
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
        sidecars = self._sidecars(info, chosen)
        async with self._turn(link.base):
            try:
                stream = await self._engine.stream(
                    link.base,
                    chosen.index,
                    subtitles=tuple(f.index for f in sidecars),
                    timeout=METADATA_SECONDS,
                )
            except EngineError as exc:
                self._unhold_unrecorded(link.base)
                raise ExtensionError(scrub(str(exc))) from None
            except asyncio.CancelledError:
                self._unhold_unrecorded(link.base)
                raise
            self._held.setdefault(link.base, set()).add(url)
            self._held.move_to_end(link.base)
        await self._keep_within_limit()
        return Streams(
            video=stream.url,
            title=links.title_of(chosen),
            subtitles=self._subtitle_links(sidecars, dict(stream.subtitles)),
        )

    def _turn(self, base: str) -> asyncio.Lock:
        return self._turns.setdefault(base, asyncio.Lock())

    async def _keep_within_limit(self) -> None:
        """A safety net: playback lets go of what it holds, so more than the limit
        held means something did not; the least recently streamed goes."""
        while len(self._held) > KEEP_STREAMED:
            old, _ = next(iter(self._held.items()))
            logger.warning("more torrents held than ever play at once; letting one go")
            del self._held[old]
            await self._release_base(old)

    @override
    async def release(self, url: str) -> None:
        """The item at `url` stopped playing (or was never played): its torrent is
        let go once no other item holds it."""
        base = links.parse(url).base
        holders = self._held.get(base)
        if holders is None:
            return
        holders.discard(url)
        if holders:
            logger.debug("a torrent stays held for another of its files")
            return
        del self._held[base]
        await self._release_base(base)

    async def _release_base(self, base: str) -> None:
        """Let the bridge drop `base`, unless a request that finished first holds it."""
        assert self._engine is not None
        async with self._turn(base):
            if base in self._held:
                logger.debug("a torrent let go of is held again; keeping it")
                return
            try:
                await self._engine.release(base)
            except EngineError as exc:
                logger.warning("could not release a torrent: {}", scrub(str(exc)))

    def _unhold_unrecorded(self, base: str) -> None:
        """A stream request that failed or was given up on may still have left the
        torrent held in the bridge: let it go, unless playback holds it anyway."""
        if base in self._held:
            return
        task = asyncio.get_running_loop().create_task(self._release_base(base))
        self._letting_go.add(task)
        task.add_done_callback(self._letting_go.discard)

    @staticmethod
    def _sidecars(info: TorrentInfo, media: TorrentFile) -> list[TorrentFile]:
        """The subtitle files that belong to `media`, at most the limit."""
        by_path = {file.path: file for file in info.files}
        wanted = match_sidecars(media.path, by_path)[:SUBTITLE_LIMIT]
        return [by_path[path] for path in wanted]

    @staticmethod
    def _subtitle_links(
        sidecars: list[TorrentFile], addresses: dict[int, str]
    ) -> tuple[SubtitleLink, ...]:
        """A link for each subtitle file given an address; the rest are left out."""
        found: list[SubtitleLink] = []
        for file in sidecars:
            name = PurePosixPath(file.path).name
            address = addresses.get(file.index)
            if address is None:
                logger.warning("no address for subtitle file {}", name)
                continue
            found.append(
                SubtitleLink(
                    url=address,
                    name=name,
                    language=language_of(name),
                    forced=is_forced(name),
                )
            )
        logger.debug(
            "{} of {} subtitle files have addresses", len(found), len(sidecars)
        )
        return tuple(found)
