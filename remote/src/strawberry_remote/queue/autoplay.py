"""Autoplay: when nothing is queued, ask the source what follows what is playing."""

import asyncio
from collections import deque
from typing import final

from strawberry_remote.common.logs import get_logger
from strawberry_remote.errors import CommandError
from strawberry_remote.ext.registry import Extensions
from strawberry_remote.queue.constants import (
    AUTOPLAY_LOOKUP_SECONDS,
    AUTOPLAY_REMEMBERED,
)
from strawberry_remote.queue.intake import Intake
from strawberry_remote.queue.playlist import Entry

logger = get_logger("autoplay")


@final
class Autoplay:
    """Offer follow-ups while suppressing recent repeats."""

    def __init__(self, extensions: Extensions, intake: Intake) -> None:
        self._extensions: Extensions = extensions
        self._intake: Intake = intake
        self._latest: object | None = None
        self._seen: deque[str] = deque(maxlen=AUTOPLAY_REMEMBERED)

    async def after(self, entry: Entry) -> Entry | None:
        """Ask the source for the next entry within the lookup budget."""
        request = object()
        self._latest = request
        if entry.item.kind != "url":
            return None
        try:
            found = await asyncio.wait_for(
                self._extensions.following(entry.target), AUTOPLAY_LOOKUP_SECONDS
            )
        except TimeoutError:
            logger.warning(
                "{}: the source did not say what follows within {:.0f}s",
                entry.item.id,
                AUTOPLAY_LOOKUP_SECONDS,
            )
            return None
        if request is not self._latest:
            logger.debug("discarded stale autoplay lookup for {}", entry.item.id)
            return None
        if found is None:
            logger.info("{}: nothing follows it", entry.item.id)
            return None
        if found.url in self._seen or found.url == entry.target:
            logger.info("{}: what follows already played; stopping", entry.item.id)
            return None
        try:
            chosen = self._intake.with_duration(
                self._intake.link(found.url, found.title), found.duration
            )
        except (CommandError, ValueError):
            logger.warning("{}: invalid autoplay link", entry.item.id)
            return None
        self._seen.extend((entry.target, found.url))
        logger.info("{}: autoplay offers {}", entry.item.id, chosen.item.id)
        item = chosen.item.model_copy(update={"auto": True})
        return chosen.model_copy(update={"item": item})
