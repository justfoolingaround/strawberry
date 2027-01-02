"""Turning what a person adds into queue entries.

Links, files from the media folder, and playlists. Nothing here changes the
queue: the caller adds what comes back and tells people about it.
"""

import asyncio
from http import HTTPStatus
from typing import final
from urllib.parse import urlparse

from strawberry_remote.common.privacy import shareable
from strawberry_remote.errors import CommandError
from strawberry_remote.ext.api import ExtensionError, Listing, MediaInfo
from strawberry_remote.ext.registry import Extensions
from strawberry_remote.library.files import MediaFolder, OutsideMediaRoot
from strawberry_remote.media import MediaReader
from strawberry_remote.media.constants import PLAYLIST_LIMIT
from strawberry_remote.models import Item
from strawberry_remote.queue.constants import (
    DIRECT_SUFFIXES,
    NETWORK_SCHEMES,
    QUICK_NAME_SECONDS,
    TITLE_LOOKUP_SECONDS,
)
from strawberry_remote.queue.playlist import Entry, Playlist


@final
class Intake:
    def __init__(
        self,
        playlist: Playlist,
        media: MediaFolder | None,
        extensions: Extensions,
        reader: MediaReader,
    ) -> None:
        self._reader = reader
        self._playlist = playlist
        self._media = media
        self._extensions = extensions

    async def is_playlist(
        self, entry: Entry, url: str, asked_for_playlist: bool
    ) -> bool:
        """The link names several things, and the person wants them all (they
        said so, or it can only mean that)."""
        if not entry.resolve:
            return False
        return asked_for_playlist or await self._extensions.multiple(url)

    def source_of(self, url: str) -> tuple[str | None, bool]:
        """The site a link is from and whether it is an adult one, as its
        extension says (the screens blur or hide what such a link shows)."""
        claimed = self._extensions.claim(url)
        return (claimed.name, claimed.adult) if claimed is not None else (None, False)

    def link(self, url: str, title: str | None) -> Entry:
        parsed = urlparse(url)
        owner = self._extensions.blocked(url)
        if owner is not None:
            raise CommandError(
                f"{owner.name} is an adult source, and adult sources are turned off",
                HTTPStatus.FORBIDDEN,
            )
        webpage = parsed.scheme in NETWORK_SCHEMES and bool(parsed.netloc)
        if not webpage and self._extensions.claim(url) is None:
            raise CommandError(
                "only http and https URLs can be played",
                HTTPStatus.UNPROCESSABLE_ENTITY,
            )
        opens_directly = webpage and parsed.path.lower().endswith(DIRECT_SUFFIXES)
        claimed = self._extensions.claim(url)
        item = Item(
            id=self._playlist.new_id(),
            # Never the raw link nor its user and password: titles are shown.
            title=title
            or parsed.path.rsplit("/", 1)[-1]
            or parsed.hostname
            or shareable(url),
            kind="url",
            detail=url,
            site=claimed.name if claimed is not None else None,
            adult=claimed.adult if claimed is not None else False,
        )
        return Entry(
            item=item, target=url, resolve=not opens_directly, titled=bool(title)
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
        return Entry(item=item, target=str(path), resolve=False, titled=bool(title))

    async def measured(self, entry: Entry) -> Entry:
        """A file's length, read from the file."""
        seconds = await self._reader.duration(entry.target)
        if seconds is None:
            return entry
        item = entry.item.model_copy(update={"duration": seconds})
        return entry.model_copy(update={"item": item})

    async def _facts(
        self, entry: Entry, seconds: float, *, quick: bool = False
    ) -> MediaInfo | None:
        ask = self._extensions.peek if quick else self._extensions.metadata
        try:
            return await asyncio.wait_for(ask(entry.target), seconds)
        except TimeoutError:
            return None

    @staticmethod
    def _described(entry: Entry, facts: MediaInfo | None) -> Entry:
        if facts is None or not facts.title:
            return entry
        item = entry.item.model_copy(
            update={
                "title": facts.title,
                "duration": facts.duration,
                "channel": facts.channel,
            }
        )
        return entry.model_copy(update={"item": item, "titled": True})

    @staticmethod
    def with_duration(entry: Entry, duration: float | None) -> Entry:
        """An entry given the length its listing already knew."""
        if duration is None:
            return entry
        item = entry.item.model_copy(update={"duration": duration})
        return entry.model_copy(update={"item": item})

    async def quick_name(self, entry: Entry) -> Entry:
        """A link's title and length if its extension answers at once; no answer
        comes back as it was."""
        return self._described(
            entry, await self._facts(entry, QUICK_NAME_SECONDS, quick=True)
        )

    async def named(self, entry: Entry) -> Entry:
        """What a pasted page is called and how long it runs, if it will say."""
        return self._described(entry, await self._facts(entry, TITLE_LOOKUP_SECONDS))

    async def listing(self, url: str) -> Listing:
        """What a link that names several things holds."""
        try:
            found = await self._extensions.listing(url, limit=PLAYLIST_LIMIT)
        except ExtensionError as exc:
            raise CommandError(str(exc), HTTPStatus.UNPROCESSABLE_ENTITY) from exc
        except Exception as exc:
            raise CommandError(
                f"could not read the link: {exc}", HTTPStatus.BAD_GATEWAY
            ) from exc
        if found is None or not found.videos:
            raise CommandError(
                "the link has nothing that can be played",
                HTTPStatus.UNPROCESSABLE_ENTITY,
            )
        return found

    def entries_of(self, listing: Listing) -> list[Entry]:
        """A queue entry for each thing a listing holds."""
        entries: list[Entry] = []
        for video in listing.videos:
            site, adult = self.source_of(video.url)
            item = Item(
                id=self._playlist.new_id(),
                title=video.title or video.url.rsplit("=", 1)[-1],
                kind="url",
                detail=video.url,
                duration=video.duration,
                site=site,
                adult=adult,
            )
            entries.append(
                Entry(
                    item=item, target=video.url, resolve=True, titled=bool(video.title)
                )
            )
        return entries

    async def playlist_pages(self, url: str) -> tuple[list[Entry], Listing]:
        """List a link's contents and make an entry for each."""
        found = await self.listing(url)
        return self.entries_of(found), found
