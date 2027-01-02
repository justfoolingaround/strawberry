"""Playing a link: looking it up through the extension that owns it."""

import asyncio
from collections import Counter
from typing import final

from strawberry_remote.common.logs import get_logger
from strawberry_remote.ext.api import ExtensionError
from strawberry_remote.ext.registry import Extensions
from strawberry_remote.media import (
    Located,
    Lookup,
    NoSuchStream,
    Source,
    SourceUnavailable,
    SubtitleFile,
)
from strawberry_remote.media.constants import RESOLVE_TIMEOUT_SECONDS

logger = get_logger("sources")


@final
class LinkHolds:
    """What extensions keep for a link (a torrent, say) lasts while any source
    plays it: the same link queued twice is let go when both are done with."""

    def __init__(self, extensions: Extensions) -> None:
        self._extensions = extensions
        self._playing: Counter[str] = Counter()
        self._releasing: set[asyncio.Task[None]] = set()

    def tie(self, source: Source, url: str) -> None:
        """`source` plays `url`: let go of it when the last such source is discarded."""
        self._playing[url] += 1

        def discarded() -> None:
            self._playing[url] -= 1
            self.failed(url)

        source.when_discarded(discarded)

    def failed(self, url: str) -> None:
        """Opening `url` failed after it was looked up: let go of what that kept,
        unless another source still plays it."""
        if self._playing[url] > 0:
            return
        del self._playing[url]
        task = asyncio.get_running_loop().create_task(self._extensions.release(url))
        self._releasing.add(task)
        task.add_done_callback(self._released)

    def _released(self, task: "asyncio.Task[None]") -> None:
        self._releasing.discard(task)
        if not task.cancelled() and task.exception() is not None:
            logger.warning("letting go of a link failed: {!r}", task.exception())


def extension_lookup(extensions: Extensions, url: str, max_height: int) -> Lookup:
    """How to look `url` up, for a picture no taller than `max_height`."""

    async def lookup() -> Located | None:
        try:
            async with asyncio.timeout(RESOLVE_TIMEOUT_SECONDS):
                found = await extensions.streams(url, max_height=max_height)
        except ExtensionError as exc:
            raise NoSuchStream(str(exc)) from None
        except TimeoutError:
            logger.error("source lookup timed out after {}s", RESOLVE_TIMEOUT_SECONDS)
            raise SourceUnavailable(
                f"looking the link up took longer than {RESOLVE_TIMEOUT_SECONDS:.0f}s"
            ) from None
        if found is None or not found.video:
            return None
        return Located(
            video=found.video,
            audio=found.audio,
            title=found.title,
            subtitles=tuple(
                SubtitleFile(
                    url=s.url,
                    name=s.name,
                    format=s.format,
                    language=s.language,
                    forced=s.forced,
                    made=s.made,
                    headers=dict(s.headers),
                )
                for s in found.subtitles
            ),
        )

    return lookup
