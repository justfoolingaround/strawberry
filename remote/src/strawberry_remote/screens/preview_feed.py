"""Pictures of the stream as it is sent, for a viewer's browser."""

import asyncio
import contextlib
from collections.abc import AsyncGenerator, Callable

from strawberry_cord import Preview

from strawberry_remote.screens.constants import IDLE_CHECK_SECONDS


async def preview_frames(
    preview: Preview, still_open: Callable[[], bool]
) -> AsyncGenerator[bytes]:
    """Newest picture first: a slow viewer skips ahead rather than falling behind."""
    newest: asyncio.Queue[bytes] = asyncio.Queue(maxsize=1)

    def keep_only_the_newest(jpeg: bytes) -> None:
        if newest.full():
            with contextlib.suppress(asyncio.QueueEmpty):
                _ = newest.get_nowait()
        with contextlib.suppress(asyncio.QueueFull):
            newest.put_nowait(jpeg)

    stop_listening = preview.listen(keep_only_the_newest)
    try:
        while still_open():
            try:
                yield await asyncio.wait_for(newest.get(), IDLE_CHECK_SECONDS)
            except TimeoutError:
                continue
    finally:
        stop_listening()
