"""Playing a link: looking it up through the extension that owns it."""

import asyncio
import concurrent.futures
import threading
from collections import Counter
from typing import final

from strawberry_remote.common.logs import get_logger
from strawberry_remote.core.media.source import (
    Located,
    NoSuchStream,
    Resolver,
    Source,
    SourceUnavailable,
    SubtitleFile,
)
from strawberry_remote.core.media.source.resolve.constants import (
    RESOLVE_TIMEOUT_SECONDS,
)
from strawberry_remote.ext.api import ExtensionError
from strawberry_remote.ext.registry import Extensions

logger = get_logger("sources")


@final
class LinkHolds:
    """What extensions keep for a link (a torrent, say) lasts while any source
    plays it: the same link queued twice is let go when both are done with."""

    def __init__(self, extensions: Extensions) -> None:
        self._extensions = extensions
        self._playing: Counter[str] = Counter()
        self._lock = threading.Lock()

    def tie(self, source: Source, url: str) -> None:
        """`source` plays `url`: let go of it when the last such source is discarded.
        Called on the event loop; the discard may come from any thread."""
        loop = asyncio.get_running_loop()
        with self._lock:
            self._playing[url] += 1

        def discarded() -> None:
            with self._lock:
                self._playing[url] -= 1
                if self._playing[url] > 0:
                    return
                del self._playing[url]
            self._release(url, loop)

        source.when_discarded(discarded)

    def failed(self, url: str) -> None:
        """Opening `url` failed after it was looked up: let go of what that kept,
        unless another source still plays it. Called on the event loop."""
        with self._lock:
            if self._playing[url] > 0:
                return
            del self._playing[url]
        self._release(url, asyncio.get_running_loop())

    def _release(self, url: str, loop: asyncio.AbstractEventLoop) -> None:
        if loop.is_closed():
            logger.debug("the event loop is gone: nothing left to let go of")
            return
        done = asyncio.run_coroutine_threadsafe(self._extensions.release(url), loop)
        done.add_done_callback(_report_release)


def _report_release(done: "concurrent.futures.Future[None]") -> None:
    if not done.cancelled() and done.exception() is not None:
        logger.warning("letting go of a link failed: {!r}", done.exception())


def extension_resolver(extensions: Extensions) -> Resolver:
    """Build the worker resolver on the application event loop."""
    loop = asyncio.get_running_loop()

    def resolve(url: str, max_height: int) -> Located | None:
        pending = asyncio.run_coroutine_threadsafe(
            extensions.streams(url, max_height=max_height), loop
        )
        try:
            found = pending.result(timeout=RESOLVE_TIMEOUT_SECONDS)
        except ExtensionError as exc:
            raise NoSuchStream(str(exc)) from None
        except (TimeoutError, concurrent.futures.TimeoutError):
            _ = pending.cancel()
            logger.error("source lookup timed out after {}s", RESOLVE_TIMEOUT_SECONDS)
            raise SourceUnavailable(
                f"looking the link up took longer than {RESOLVE_TIMEOUT_SECONDS}s"
            ) from None
        if found is None or not found.video:
            return None
        return Located(
            video=found.video,
            audio=found.audio,
            title=found.title,
            subtitles=tuple(
                SubtitleFile(
                    url=s.url, name=s.name, language=s.language, forced=s.forced
                )
                for s in found.subtitles
            ),
        )

    return resolve
