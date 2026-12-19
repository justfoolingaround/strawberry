"""Turning what a person adds into queue entries.

Links, files from the media folder, and playlists. Nothing here changes the
queue: the caller adds what comes back and tells people about it.
"""

import asyncio
from http import HTTPStatus
from typing import final
from urllib.parse import urlparse

from strawberry.app.errors import CommandError
from strawberry.app.library.files import MediaFolder, OutsideMediaRoot
from strawberry.app.models import Item
from strawberry.app.queue.constants import (
    DIRECT_SUFFIXES,
    NETWORK_SCHEMES,
    TITLE_WAIT_SECONDS,
)
from strawberry.app.queue.playlist import Entry, Playlist
from strawberry.core.media.source import (
    SourceUnavailable,
    is_playlist_url,
    list_videos,
)
from strawberry.core.media.source.resolve.ytdlp import Listing


@final
class Intake:
    def __init__(self, playlist: Playlist, media: MediaFolder | None) -> None:
        self._playlist = playlist
        self._media = media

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

    async def named(self, entry: Entry) -> Entry:
        """Learn what a pasted page is called, so it is queued by name."""
        lookup = asyncio.ensure_future(
            asyncio.to_thread(list_videos, entry.target, limit=1, playlist=False)
        )
        try:
            listing = await asyncio.wait_for(asyncio.shield(lookup), TITLE_WAIT_SECONDS)
        except (TimeoutError, SourceUnavailable, OSError):
            _ = lookup.add_done_callback(lambda f: f.exception())
            return entry
        title = listing.videos[0].title if listing.videos else None
        if not title:
            return entry
        return Entry(
            item=entry.item.model_copy(update={"title": title}),
            target=entry.target,
            ytdlp=entry.ytdlp,
            titled=True,
        )

    async def playlist_pages(self, url: str) -> tuple[list[Entry], Listing]:
        """List a playlist and make an entry per video, by page."""
        try:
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
