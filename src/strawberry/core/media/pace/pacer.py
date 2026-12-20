"""Spreads a video frame's packets over time on the event loop."""

from __future__ import annotations

import asyncio
import contextlib
from collections import deque
from collections.abc import Callable
from typing import Annotated, final

from strawberry.core.media.frames import Media
from strawberry.core.media.pace.constants import MIN_SLEEP


@final
class Pacer:
    """Paces video at `interval` seconds per packet; everything else is immediate.

    One exception keeps DAVE's nonces in order. A receiver accepts frames
    that arrive a little out of order, but only after its first frame: if
    that is a later nonce, every earlier one is rejected. So after `arm_order`
    (and at the start) audio queues behind the video already submitted, until
    that video has gone out; from then on audio is immediate again.
    """

    loop: asyncio.AbstractEventLoop
    interval: float
    resync: float
    dropped: Annotated[int, "how many times a stale schedule was abandoned"]

    def __init__(
        self,
        loop: asyncio.AbstractEventLoop,
        transmit: Callable[[bytes], None],
        *,
        interval: float = 0.005,
        resync: float = 0.033,
    ) -> None:
        self.loop = loop
        self.interval = interval
        self.resync = resync
        self.dropped = 0
        self._transmit = transmit
        self._queue: deque[tuple[float, bytes]] = deque()
        self._next_at = 0.0
        self._ordered = True
        self._wake = asyncio.Event()
        self._task: asyncio.Task[None] | None = None

    def start(self) -> None:
        if self._task is None:
            self._task = self.loop.create_task(self._run())

    async def close(self) -> None:
        task, self._task = self._task, None
        if task is not None:
            _ = task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        self._queue.clear()

    def submit(self, packet: bytes, media: Media | None) -> None:
        """Queue a packet for sending. Safe from any thread."""
        _ = self.loop.call_soon_threadsafe(self._enqueue, packet, media)

    def arm_order(self) -> None:
        """The next frames are the first under a new key: send in submit order.

        Safe from any thread; it takes effect in order with the packets."""
        _ = self.loop.call_soon_threadsafe(self._arm)

    def _arm(self) -> None:
        self._ordered = True

    def _enqueue(self, packet: bytes, media: Media | None) -> None:
        if media == "audio" and self._ordered and self._queue:
            self._queue.append((self.loop.time(), packet))
            self._wake.set()
            return
        if media != "video":
            if media == "audio":
                self._ordered = False
            self._transmit(packet)
            return
        now = self.loop.time()
        if self._next_at < now - self.resync:
            self.dropped += 1
            self._next_at = now
        due = max(now, self._next_at)
        self._next_at = due + self.interval
        self._queue.append((due, packet))
        self._wake.set()

    async def _run(self) -> None:
        while True:
            if not self._queue:
                self._wake.clear()
                _ = await self._wake.wait()
                continue
            due, packet = self._queue[0]
            delay = due - self.loop.time()
            if delay > MIN_SLEEP:
                await asyncio.sleep(delay)
            _ = self._queue.popleft()
            self._transmit(packet)
            if not self._queue:
                self._ordered = False
