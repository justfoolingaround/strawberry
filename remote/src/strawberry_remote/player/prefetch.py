"""Opening the next item before its turn, so the hand-over does not wait on
looking its link up."""

import asyncio
from collections.abc import Callable
from typing import Annotated, final

from strawberry_remote.common.logs import context, get_logger, hidden
from strawberry_remote.core.facade import open_source
from strawberry_remote.core.media.accel import Acceleration
from strawberry_remote.core.media.source import Resolver, Source
from strawberry_remote.core.playback import Playback
from strawberry_remote.ext.registry import Extensions
from strawberry_remote.models import Settings
from strawberry_remote.player.stage import Stage
from strawberry_remote.queue.playlist import Entry
from strawberry_remote.sources import LinkHolds, extension_resolver

logger = get_logger("webui.controller")


@final
class Prefetch:
    def __init__(
        self,
        max_height: Callable[[], int],
        extensions: Extensions,
        accel: Callable[[], Acceleration],
    ) -> None:
        self._max_height = max_height
        self._extensions = extensions
        self._accel = accel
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
        try:
            source = await asyncio.to_thread(
                open_source,
                entry.target,
                resolver=self._resolver(entry),
                max_height=self._max_height(),
            )
        except Exception:
            self._failed(entry)
            raise
        self._tie(entry, source)
        return source

    def _tie(self, entry: Entry, source: Source) -> None:
        """What the extension keeps for the item's link lasts as long as its source."""
        if entry.resolve:
            self._holds.tie(source, entry.target)

    def _failed(self, entry: Entry) -> None:
        """The link was looked up (a torrent held, say) but would not open."""
        if entry.resolve:
            self._holds.failed(entry.target)

    def _resolver(self, entry: Entry) -> Resolver | None:
        """How to look the item's link up, if it is a link to look up. Built on
        the event loop's thread: the lookups run there."""
        return extension_resolver(self._extensions) if entry.resolve else None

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

    def start(
        self, next_entry: Entry | None, stage: Stage | None, settings: Settings
    ) -> None:
        """Begin opening whatever is next."""
        if next_entry is None:
            return
        if self._ahead is not None:
            if self._ahead[0] == next_entry.item.id:
                return
            self.drop()
        logger.info("opening the next item ahead: {}", hidden(next_entry.item.title))
        with context(item=next_entry.item.title, item_id=next_entry.item.id):
            opening = asyncio.ensure_future(
                asyncio.to_thread(
                    self._open, next_entry, self._resolver(next_entry), stage, settings
                )
            )
        opening.add_done_callback(lambda done: self._tie_opened(next_entry, done))
        self._ahead = (next_entry.item.id, opening)

    def _tie_opened(self, entry: Entry, done: "asyncio.Future[Source]") -> None:
        if done.cancelled() or done.exception() is not None:
            self._failed(entry)
        else:
            self._tie(entry, done.result())

    def _open(
        self,
        entry: Entry,
        resolver: Resolver | None,
        stage: Stage | None,
        settings: Settings,
    ) -> Source:
        """Open the item and, when the stream it will play on is known, start."""
        source = open_source(
            entry.target, resolver=resolver, max_height=self._max_height()
        )
        # Warmed only for a playback of this process: Straw Player reads its own.
        local = stage is not None and isinstance(stage.playback, Playback)
        if local and stage is not None and stage.playback.codec is not None:
            _ = source.configure(
                stage.playback.codec,
                profile=settings.profile,
                plan=stage.plan,
                accel=self._accel(),
            )
            source.warm()
        return source


def discard_when_done(task: "asyncio.Task[Source]") -> None:
    """A source opened ahead that nothing wants: close it when it arrives."""

    def close(done: "asyncio.Task[Source]") -> None:
        if not done.cancelled() and done.exception() is None:
            done.result().discard()

    task.add_done_callback(close)
