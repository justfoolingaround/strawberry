"""Turning what a person adds into queue entries.

Links, files from the media folder, and playlists. Nothing here changes the
queue: the caller adds what comes back and tells people about it.
"""

import asyncio
from http import HTTPStatus
from typing import final
from urllib.parse import urlparse

import aiohttp

from strawberry.app.errors import CommandError
from strawberry.app.library.files import MediaFolder, OutsideMediaRoot
from strawberry.app.models import Item
from strawberry.app.queue.constants import (
    DIRECT_SUFFIXES,
    NETWORK_SCHEMES,
    QUICK_NAME_SECONDS,
    QUICK_PLAYLIST_SECONDS,
    QUICK_REQUEST_SECONDS,
    TITLE_LOOKUP_SECONDS,
)
from strawberry.app.queue.playlist import Entry, Playlist
from strawberry.core.media.source import (
    SourceUnavailable,
    container_seconds,
    is_playlist_url,
    list_videos,
)
from strawberry.core.media.source.resolve.innertube import (
    InnerTube,
    playlist_id_of,
    video_id_of,
)
from strawberry.core.media.source.resolve.listing import Listing


@final
class Intake:
    def __init__(self, playlist: Playlist, media: MediaFolder | None) -> None:
        self._playlist = playlist
        self._media = media
        self._session: aiohttp.ClientSession | None = None

    def _quick(self) -> InnerTube:
        """YouTube's quick route, over one session kept until `close`."""
        if self._session is None:
            self._session = aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=QUICK_REQUEST_SECONDS)
            )
        return InnerTube(self._session)

    async def close(self) -> None:
        if self._session is not None:
            await self._session.close()
            self._session = None

    @staticmethod
    def is_playlist(entry: Entry, url: str, asked_for_playlist: bool) -> bool:
        return entry.ytdlp and (asked_for_playlist or is_playlist_url(url))

    def link(self, url: str, title: str | None) -> Entry:
        parsed = urlparse(url)
        if parsed.scheme not in NETWORK_SCHEMES or not parsed.netloc:
            raise CommandError(
                "only http and https URLs can be played",
                HTTPStatus.UNPROCESSABLE_ENTITY,
            )
        opens_directly = parsed.path.lower().endswith(DIRECT_SUFFIXES)
        item = Item(
            id=self._playlist.new_id(),
            title=title or parsed.path.rsplit("/", 1)[-1] or parsed.netloc,
            kind="url",
            detail=url,
        )
        return Entry(
            item=item, target=url, ytdlp=not opens_directly, titled=bool(title)
        )

    def file(self, relative: str, title: str | None) -> Entry:
        if self._media is None:
            raise CommandError("no media folder is configured", HTTPStatus.NOT_FOUND)
        try:
            path = self._media.file(relative)
        except (OutsideMediaRoot, FileNotFoundError):
            raise CommandError("no such file", HTTPStatus.NOT_FOUND) from None
        item = Item(
            id=self._playlist.new_id(),
            title=title or path.stem,
            kind="file",
            detail=self._media.relative(path),
        )
        return Entry(item=item, target=str(path), ytdlp=False, titled=bool(title))

    async def measured(self, entry: Entry) -> Entry:
        """A file's length, read from the file."""
        seconds = await asyncio.to_thread(container_seconds, entry.target)
        if seconds is None:
            return entry
        item = entry.item.model_copy(update={"duration": seconds})
        return entry.model_copy(update={"item": item})

    async def quick_name(self, entry: Entry) -> Entry:
        """A YouTube link's title and length from the quick route, if it answers
        at once; any other link, or no answer, comes back as it was."""
        video_id = video_id_of(entry.target)
        if video_id is None:
            return entry
        try:
            facts = await asyncio.wait_for(
                self._quick().video(video_id), QUICK_NAME_SECONDS
            )
        except (TimeoutError, aiohttp.ClientError):
            return entry
        if facts is None:
            return entry
        item = entry.item.model_copy(
            update={"title": facts.title, "duration": facts.duration}
        )
        return entry.model_copy(update={"item": item, "titled": True})

    async def named(self, entry: Entry) -> Entry:
        """What a pasted page is called and how long it runs, if it will say."""
        try:
            listing = await asyncio.wait_for(
                asyncio.to_thread(list_videos, entry.target, limit=1, playlist=False),
                TITLE_LOOKUP_SECONDS,
            )
        except (TimeoutError, SourceUnavailable, OSError):
            return entry
        video = listing.videos[0] if listing.videos else None
        title = video.title if video else None
        if not title or video is None:
            return entry
        return Entry(
            item=entry.item.model_copy(
                update={"title": title, "duration": video.duration}
            ),
            target=entry.target,
            ytdlp=entry.ytdlp,
            titled=True,
        )

    async def _quick_listing(self, url: str) -> Listing | None:
        playlist_id = playlist_id_of(url)
        if playlist_id is None:
            return None
        try:
            return await asyncio.wait_for(
                self._quick().playlist(playlist_id), QUICK_PLAYLIST_SECONDS
            )
        except (TimeoutError, aiohttp.ClientError):
            return None

    async def playlist_pages(self, url: str) -> tuple[list[Entry], Listing]:
        """List a playlist and make an entry per video, by page."""
        try:
            listing = await self._quick_listing(url)
            if listing is None:
                listing = await asyncio.to_thread(list_videos, url)
        except SourceUnavailable as exc:
            raise CommandError(str(exc), HTTPStatus.UNPROCESSABLE_ENTITY) from exc
        except Exception as exc:
            raise CommandError(
                f"could not read the playlist: {exc}", HTTPStatus.BAD_GATEWAY
            ) from exc
        entries = [
            Entry(
                item=Item(
                    id=self._playlist.new_id(),
                    title=video.title or video.url.rsplit("=", 1)[-1],
                    kind="url",
                    detail=video.url,
                    duration=video.duration,
                ),
                target=video.url,
                ytdlp=True,
                titled=bool(video.title),
            )
            for video in listing.videos
        ]
        if not entries:
            raise CommandError(
                "the playlist has no videos that can be played",
                HTTPStatus.UNPROCESSABLE_ENTITY,
            )
        return entries, listing
