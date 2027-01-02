"""What the player writes down so a later run can carry on, and the report of
what was played.

The player describes itself as a `PlayerSnapshot` when asked; this turns that
into ledger rows. It owns the write schedule (many changes make one write) and
the last session that could be picked up.
"""

import asyncio
from collections.abc import Callable
from typing import Annotated, final

from strawberry_remote.common.logs import get_logger
from strawberry_remote.common.models import Frozen
from strawberry_remote.models import PlayedOut, ResumeOut
from strawberry_remote.queue.playlist import Entry
from strawberry_remote.resume.constants import WRITE_DELAY_SECONDS
from strawberry_remote.resume.ledger import Ledger
from strawberry_remote.resume.records import (
    Resumable,
    SavedChannel,
    SavedItem,
    SavedPlayer,
)

logger = get_logger("webui.controller")


class PlayerSnapshot(Frozen):
    playing: Entry | None
    playing_title: Annotated[
        str | None,
        "the title the item is shown under now (it may have been found out late)",
    ]
    position: float
    waiting: list[Entry]
    settings_json: str
    quality_floor: tuple[int, int, int] | None
    paused: bool


def saved_item(entry: Entry, title: str | None = None) -> SavedItem:
    return SavedItem(
        item_id=entry.item.id,
        title=title or entry.item.title,
        kind=entry.item.kind,
        detail=entry.item.detail,
        target=entry.target,
        resolve=entry.resolve,
        titled=entry.titled,
    )


@final
class Bookkeeping:
    def __init__(
        self,
        ledger: Ledger | None,
        snapshot: Callable[[], PlayerSnapshot | None],
    ) -> None:
        self._ledger = ledger
        self._snapshot = snapshot
        self._write_handle: asyncio.TimerHandle | None = None
        self.incognito: Annotated[
            bool, "nothing watched is written: no plays, and a session with no queue"
        ] = False
        self.resumable: Annotated[
            Resumable | None,
            "the last session, when it could be picked up and is not yet",
        ] = None

    def load_last_session(self) -> Resumable | None:
        return self._ledger.resumable() if self._ledger is not None else None

    def joined(self, channel: SavedChannel) -> None:
        self.resumable = None
        if self._ledger is not None:
            self._ledger.joined(channel)

    def left_on_purpose(self) -> None:
        self.resumable = None
        if self._ledger is not None:
            self._ledger.left()

    def offer(self, in_a_channel: bool) -> ResumeOut | None:
        saved = self.resumable
        if saved is None or in_a_channel:
            return None
        first = saved.playing or (saved.queue[0] if saved.queue else None)
        channel = saved.channel
        name = channel.channel_name or channel.channel_id
        return ResumeOut(
            channel=f"{channel.guild_name} · {name}" if channel.guild_name else name,
            queued=len(saved.queue) + (1 if saved.playing else 0),
            title=first.title if first else None,
            position=saved.position if saved.playing else 0.0,
        )

    def write_soon(self) -> None:
        """Bring the ledger up to date shortly: many changes make one write."""
        if self._ledger is None or self._write_handle is not None:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._write_handle = loop.call_later(WRITE_DELAY_SECONDS, self.write_now)

    def write_now(self) -> None:
        handle, self._write_handle = self._write_handle, None
        if handle is not None:
            handle.cancel()
        snapshot = self._snapshot()
        if self._ledger is None or snapshot is None:
            return
        playing = (
            saved_item(snapshot.playing, snapshot.playing_title)
            if snapshot.playing is not None and not self.incognito
            else None
        )
        waiting = [] if self.incognito else snapshot.waiting
        try:
            self._ledger.snapshot(
                playing,
                snapshot.position if playing else 0.0,
                [saved_item(entry) for entry in waiting],
                SavedPlayer(
                    settings=snapshot.settings_json,
                    floor=snapshot.quality_floor,
                    paused=snapshot.paused,
                ),
            )
        except Exception:
            logger.exception("could not record the session")

    def forget(self, kind: str, detail: str) -> int:
        """Remove one thing from the history; how many plays went."""
        return 0 if self._ledger is None else self._ledger.forget(kind, detail)

    def forget_all(self) -> int:
        return 0 if self._ledger is None else self._ledger.forget_all()

    def history(self, limit: int) -> list[PlayedOut]:
        """What was played lately, newest first."""
        if self._ledger is None:
            return []
        return [
            PlayedOut(
                title=p.title,
                kind="file" if p.kind == "file" else "url",
                detail=p.detail,
                source=p.detail,
                channel=(
                    f"{p.guild_name} · {p.channel_name}"
                    if p.guild_name and p.channel_name
                    else p.channel_name
                ),
                started_at=p.started_at,
                seconds=p.seconds,
                reason=p.reason,
            )
            for p in self._ledger.history(limit)
        ]

    def play_started(self, entry: Entry, channel: SavedChannel | None) -> int | None:
        if self._ledger is None or self.incognito:
            return None
        try:
            return self._ledger.play_started(saved_item(entry), channel)
        except Exception:
            logger.exception("could not record the start of a play")
            return None

    def play_ended(self, play: int | None, seconds: float, reason: str) -> None:
        if play is None or self._ledger is None:
            return
        try:
            self._ledger.play_ended(play, seconds, reason)
        except Exception:
            logger.exception("could not record the end of a play")
