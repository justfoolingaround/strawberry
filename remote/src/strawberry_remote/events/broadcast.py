"""Fan-out of state changes and notices to every subscriber."""

import asyncio
import contextlib
from typing import Annotated, Literal, NotRequired, TypedDict, final

from strawberry_remote.events.constants import (
    DEFAULT_NOTICE_SECONDS,
    NOTICE_SECONDS,
    SUBSCRIBER_BACKLOG,
)

NoticeLevel = Literal["info", "success", "warning", "error"]


class StateMessage(TypedDict):
    type: Literal["state"]
    state: Annotated[dict[str, object], "the `State` model, dumped"]


class NoticeMessage(TypedDict):
    """A toast. `kind` picks how the browser shows it."""

    type: Literal["notice"]
    id: str
    level: NoticeLevel
    kind: str
    title: str | None
    message: str
    ttl_ms: int
    count: Annotated[NotRequired[int], "playlist: how many were added"]
    seconds: Annotated[NotRequired[int], "upnext: seconds until it starts"]
    position: Annotated[NotRequired[int], "queued: where in the queue it went"]


PushMessage = StateMessage | NoticeMessage


@final
class Broadcaster:
    def __init__(self, boot: str) -> None:
        self._boot = boot
        self._subscribers: set[asyncio.Queue[PushMessage]] = set()
        self._notice_count = 0

    def subscribe(self, first: PushMessage) -> asyncio.Queue[PushMessage]:
        queue: asyncio.Queue[PushMessage] = asyncio.Queue(maxsize=SUBSCRIBER_BACKLOG)
        self._subscribers.add(queue)
        queue.put_nowait(first)
        return queue

    def unsubscribe(self, queue: asyncio.Queue[PushMessage]) -> None:
        self._subscribers.discard(queue)

    def broadcast(self, message: PushMessage) -> None:
        for queue in self._subscribers:
            if queue.full():
                with contextlib.suppress(asyncio.QueueEmpty):
                    _ = queue.get_nowait()
            queue.put_nowait(message)

    def notice(
        self,
        level: NoticeLevel,
        message: str,
        *,
        kind: str | None = None,
        title: str | None = None,
        ttl: float | None = None,
        count: int | None = None,
        seconds: int | None = None,
        position: int | None = None,
    ) -> None:
        """Tell every open browser something, to be shown as a toast."""
        self._notice_count += 1
        stays = (
            ttl
            if ttl is not None
            else NOTICE_SECONDS.get(level, DEFAULT_NOTICE_SECONDS)
        )
        notice: NoticeMessage = {
            "type": "notice",
            "id": f"{self._boot}-{self._notice_count}",
            "level": level,
            "kind": kind or level,
            "title": title,
            "message": message,
            "ttl_ms": int(stays * 1000),
        }
        if count is not None:
            notice["count"] = count
        if seconds is not None:
            notice["seconds"] = seconds
        if position is not None:
            notice["position"] = position
        self.broadcast(notice)
