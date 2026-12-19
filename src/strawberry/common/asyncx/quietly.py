import asyncio
import contextlib
from collections.abc import Awaitable


async def quietly(awaitable: Awaitable[object]) -> None:
    """Wait for `awaitable`, ignoring how it ends (cleanup that must not raise)."""
    with contextlib.suppress(asyncio.CancelledError, Exception):
        _ = await awaitable
