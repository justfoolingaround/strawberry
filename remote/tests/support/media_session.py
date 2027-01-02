"""A slate on a live fake-Discord stream, the starting point for playback tests.

The stall and switch tests all begin the same way: join the fake's voice
channel, open a Go Live stream, and start a slate on it so that items can be
swapped in. This is that, once.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator, Callable
from typing import Any

from strawberry_cord_testing.fake_discord import FakeDiscord

from strawberry_remote.core.media.source.slate import SlateSource, blank
from strawberry_remote.core.media.source.source import VideoPlan
from strawberry_remote.core.playback import play as stream

from .client import joined_channel

PLAN = VideoPlan(width=320, height=240, fps=30, bitrate=800_000, bitrate_max=1_100_000)


async def until(
    predicate: Callable[[], object], what: str, timeout: float = 15.0
) -> None:
    """Wait for `predicate`, failing with what was being waited for."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while not predicate():
        if loop.time() > deadline:
            raise AssertionError(f"timed out waiting for {what}")
        await asyncio.sleep(0.05)


@contextlib.asynccontextmanager
async def slate_playback(
    fake: FakeDiscord, plan: VideoPlan = PLAN
) -> AsyncIterator[tuple[Any, SlateSource, Any]]:
    """Yield (stream connection, slate, playback), the slate already configured
    for the connection's codec and the playback running on it."""
    slate = SlateSource(lambda t, w, h: blank(w, h, (0, 40, 90)), plan)
    async with joined_channel(fake) as joined:
        conn = await joined.gateway.create_stream(
            joined.session,
            joined.voice,
            preferred_region="fake-region",
            video_codec="H264",
        )
        try:
            _ = slate.configure(conn.video_codec)
            async with stream(conn, slate, repeat=False, audio=True) as playback:
                yield conn, slate, playback
        finally:
            await conn.close()
