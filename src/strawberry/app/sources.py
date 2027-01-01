"""Playing a link: looking it up through the extension that owns it."""

import asyncio
import concurrent.futures
from collections.abc import Callable

from strawberry.common.logs import get_logger
from strawberry.core.media.source import (
    Located,
    NoSuchStream,
    Resolver,
    Source,
    SourceUnavailable,
    SubtitleFile,
)
from strawberry.core.media.source.resolve.constants import RESOLVE_TIMEOUT_SECONDS
from strawberry.ext.api import ExtensionError
from strawberry.ext.registry import Extensions

logger = get_logger("sources")


def extension_releaser(extensions: Extensions) -> Callable[[Source, str], None]:
    """How to tie what an extension keeps for a link to the source playing it:
    built on the event loop, used from any thread."""
    loop = asyncio.get_running_loop()

    def tie(source: Source, url: str) -> None:
        def release() -> None:
            if loop.is_closed():
                logger.debug("the event loop is gone: nothing left to let go of")
                return
            _ = asyncio.run_coroutine_threadsafe(extensions.release(url), loop)

        source.when_discarded(release)

    return tie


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
