"""Opening the next item before its turn, so the hand-over does not wait on
looking its link up."""

import asyncio
from collections.abc import Callable
from typing import Annotated, final

from strawberry_remote.common.logs import context, get_logger, hidden
from strawberry_remote.ext.registry import Extensions
from strawberry_remote.media import MediaReader, Source
from strawberry_remote.queue.playlist import Entry
from strawberry_remote.sources import LinkHolds, extension_lookup

logger = get_logger("webui.controller")


@final
class Prefetch:
    def __init__(
        self,
        reader: MediaReader,
        extensions: Extensions,
        *,
        max_height: Callable[[], int],
        picture: Callable[[], bool],
    ) -> None:
        self._reader = reader
        self._extensions = extensions
        self._max_height = max_height
        self._picture = picture
        self._holds = LinkHolds(extensions)
        self._ahead: Annotated[
            tuple[str, asyncio.Task[Source]] | None,
            "the item being opened ahead of its turn: (item id, task)",
        ] = None

    async def take(self, entry: Entry) -> Source:
        """The item's source: the one opened ahead if there is one."""
        ahead, self._ahead = self._ahead, None
        if ahead is not None:
            item_id, task = ahead
            if item_id == entry.item.id:
                return await task
            discard_when_done(task)
        return await self._open(entry)

    async def _open(self, entry: Entry) -> Source:
        """Open the item. What its extension keeps for the link (a torrent, say) lasts
        as long as the source, and goes at once if it would not open."""
        if not entry.resolve:
            return await self._reader.open(entry.target, picture=self._picture())
        lookup = extension_lookup(self._extensions, entry.target, self._max_height())
        try:
            source = await self._reader.open(
                entry.target, lookup, picture=self._picture()
            )
        except BaseException:
            self._holds.failed(entry.target)
            raise
        self._holds.tie(source, entry.target)
        return source

    def ready(self, item_id: str) -> bool:
        """The item is already opened and waiting for its turn."""
        if self._ahead is None or self._ahead[0] != item_id:
            return False
        task = self._ahead[1]
        return task.done() and not task.cancelled() and task.exception() is None

    def opening(self) -> "asyncio.Task[Source] | None":
        """The source being opened ahead, if one is."""
        return self._ahead[1] if self._ahead is not None else None

    def drop(self) -> None:
        ahead, self._ahead = self._ahead, None
        if ahead is not None:
            discard_when_done(ahead[1])

    def start(self, next_entry: Entry | None) -> None:
        """Begin opening whatever is next."""
        if next_entry is None:
            return
        if self._ahead is not None:
            if self._ahead[0] == next_entry.item.id:
                return
            self.drop()
        logger.info("opening the next item ahead: {}", hidden(next_entry.item.title))
        with context(item=next_entry.item.title, item_id=next_entry.item.id):
            opening = asyncio.create_task(self._open(next_entry), name="prefetch")
        self._ahead = (next_entry.item.id, opening)


def discard_when_done(task: "asyncio.Future[Source]") -> None:
    """A source that nothing wants any more: close it when it arrives."""

    def close(done: "asyncio.Future[Source]") -> None:
        if done.cancelled():
            return
        failure = done.exception()
        if failure is not None:
            logger.info("an unwanted item could not be opened either: {}", failure)
            return
        logger.debug("discarding a source that opened after its item moved on")
        done.result().discard()

    task.add_done_callback(close)
