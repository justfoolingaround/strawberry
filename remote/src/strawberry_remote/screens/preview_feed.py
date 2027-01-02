"""Pictures of the stream as it is sent, for a viewer's browser."""

import asyncio
import contextlib
from collections.abc import AsyncGenerator, Callable

from strawberry_remote.engine import AnyPreview
from strawberry_remote.screens.constants import IDLE_CHECK_SECONDS


async def preview_frames(
    preview: AnyPreview, still_open: Callable[[], bool]
) -> AsyncGenerator[bytes]:
    """Newest picture first: a slow viewer skips ahead rather than falling behind."""
    loop = asyncio.get_running_loop()
    newest: asyncio.Queue[bytes] = asyncio.Queue(maxsize=1)

    def keep_only_the_newest(jpeg: bytes) -> None:
        if newest.full():
            with contextlib.suppress(asyncio.QueueEmpty):
                _ = newest.get_nowait()
        with contextlib.suppress(asyncio.QueueFull):
            newest.put_nowait(jpeg)

    def on_picture(jpeg: bytes) -> None:
        with contextlib.suppress(RuntimeError):
            _ = loop.call_soon_threadsafe(keep_only_the_newest, jpeg)

    stop_listening = preview.listen(on_picture)
    try:
        while still_open():
            try:
                yield await asyncio.wait_for(newest.get(), IDLE_CHECK_SECONDS)
            except TimeoutError:
                continue
    finally:
        stop_listening()
