"""Bookkeeping in one small SQLite file."""

import sqlite3
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import NamedTuple, Protocol, cast

from pydantic import JsonValue, TypeAdapter

from strawberry_remote.common.logs import get_logger
from strawberry_remote.resume.constants import ITEM, MIGRATIONS, SCHEMA_VERSION
from strawberry_remote.resume.records import (
    Played,
    Resumable,
    SavedChannel,
    SavedItem,
    SavedPlayer,
)

logger = get_logger("ledger")

_SETTINGS: TypeAdapter[dict[str, JsonValue]] = TypeAdapter(dict[str, JsonValue])


class _Fetching(Protocol):
    """`sqlite3.Cursor` as far as we use it; the standard library types its rows
    as `Any`."""

    def fetchall(self) -> list[tuple[object, ...]]: ...
    def fetchone(self) -> tuple[object, ...] | None: ...


def _fetch_all(cursor: sqlite3.Cursor) -> list[tuple[object, ...]]:
    return cast("_Fetching", cursor).fetchall()


def _fetch_one(cursor: sqlite3.Cursor) -> tuple[object, ...] | None:
    return cast("_Fetching", cursor).fetchone()


def _all[R](cursor: sqlite3.Cursor, row: Callable[..., R]) -> list[R]:
    return [row(*cells) for cells in _fetch_all(cursor)]


def _one[R](cursor: sqlite3.Cursor, row: Callable[..., R]) -> R | None:
    cells = _fetch_one(cursor)
    return row(*cells) if cells is not None else None


class _VersionRow(NamedTuple):
    version: int


class _SessionRow(NamedTuple):
    channel_id: str
    guild_id: str | None
    guild_name: str | None
    channel_name: str | None
    joined_at: float


class _QueuedRow(NamedTuple):
    item_id: str
    title: str
    kind: str
    detail: str
    target: str
    resolve: int
    titled: int


class _PlayingRow(NamedTuple):
    item_id: str
    title: str
    kind: str
    detail: str
    target: str
    resolve: int
    titled: int
    position: float


class _PlayerRow(NamedTuple):
    settings: str
    floor: str | None
    paused: int


class _PlayedRow(NamedTuple):
    id: int
    title: str
    kind: str
    detail: str
    channel_name: str | None
    guild_name: str | None
    started_at: float
    seconds: float | None
    reason: str | None


def _cells(item: SavedItem) -> tuple[object, ...]:
    return (
        item.item_id,
        item.title,
        item.kind,
        item.detail,
        item.target,
        int(item.resolve),
        int(item.titled),
    )


class Ledger:
    def __init__(self, path: str | Path = ":memory:") -> None:
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._db: sqlite3.Connection = sqlite3.connect(
            str(path), check_same_thread=False
        )
        self._lock: threading.Lock = threading.Lock()
        with self._lock:
            if str(path) != ":memory:":
                _ = self._db.execute("PRAGMA journal_mode=WAL")
                _ = self._db.execute("PRAGMA synchronous=NORMAL")
            self._migrate()
            _ = self._db.execute(
                "UPDATE plays SET reason = 'interrupted' WHERE ended_at IS NULL"
            )
            self._db.commit()

    def _migrate(self) -> None:
        found = _one(self._db.execute("PRAGMA user_version"), _VersionRow)
        version = found.version if found else 0
        if version > SCHEMA_VERSION:
            raise RuntimeError(
                f"the ledger is from a newer version (schema {version}); "
                + f"this one understands up to {SCHEMA_VERSION}"
            )
        for step in range(version, SCHEMA_VERSION):
            _ = self._db.executescript(MIGRATIONS[step])
            _ = self._db.execute(f"PRAGMA user_version = {step + 1}")

    def close(self) -> None:
        with self._lock:
            self._db.close()

    def stored(self, extension_id: str) -> Mapping[str, object] | None:
        """What was last set for an extension; None if nothing, or unreadable."""
        with self._lock:
            row = cast(
                "_Fetching",
                self._db.execute(
                    "SELECT settings FROM extension_settings WHERE id = ?",
                    (extension_id,),
                ),
            ).fetchone()
        if row is None:
            return None
        try:
            return _SETTINGS.validate_json(str(row[0]))
        except ValueError:
            logger.warning("the kept settings of {} are unreadable", extension_id)
            return None

    def store(self, extension_id: str, values: Mapping[str, JsonValue]) -> None:
        """Keep what is set for an extension, in place of what was."""
        text = _SETTINGS.dump_json(dict(values)).decode()
        with self._lock, self._db:
            _ = self._db.execute(
                "INSERT OR REPLACE INTO extension_settings (id, settings) "
                + "VALUES (?, ?)",
                (extension_id, text),
            )

    def _forget_what_was_playing(self) -> None:
        """Clear the queue, the item and the player's settings. Runs inside the
        caller's transaction."""
        for table in ("queue", "playing", "player"):
            _ = self._db.execute(f"DELETE FROM {table}")

    def joined(self, channel: SavedChannel, *, now: float | None = None) -> None:
        """The stream is in `channel`. Starts a new session, with nothing
        queued: what was waiting belonged to the one before."""
        stamp = time.time() if now is None else now
        with self._lock, self._db:
            self._forget_what_was_playing()
            _ = self._db.execute(
                "INSERT OR REPLACE INTO session "
                + "(id, channel_id, guild_id, guild_name, channel_name, "
                + "joined_at, left_at) VALUES (1, ?, ?, ?, ?, ?, NULL)",
                (
                    channel.channel_id,
                    channel.guild_id,
                    channel.guild_name,
                    channel.channel_name,
                    stamp,
                ),
            )

    def left(self, *, now: float | None = None) -> None:
        """The channel was left on purpose: do not offer to go back."""
        stamp = time.time() if now is None else now
        with self._lock, self._db:
            _ = self._db.execute(
                "UPDATE session SET left_at = ? WHERE id = 1 AND left_at IS NULL",
                (stamp,),
            )
            self._forget_what_was_playing()

    def snapshot(
        self,
        playing: SavedItem | None,
        position: float,
        queue: Sequence[SavedItem],
        player: SavedPlayer | None = None,
    ) -> None:
        """What is playing, how far in, what waits, and how the player was set.
        Replaces the last one; ignored when there is no session to attach it to."""
        with self._lock, self._db:
            if (
                self._db.execute("SELECT 1 FROM session WHERE id = 1").fetchone()
                is None
            ):
                return
            _ = self._db.execute("DELETE FROM queue")
            _ = self._db.executemany(
                f"INSERT INTO queue (slot, {ITEM}) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                [(slot, *_cells(item)) for slot, item in enumerate(queue)],
            )
            _ = self._db.execute("DELETE FROM player")
            if player is not None:
                floor = ",".join(map(str, player.floor)) if player.floor else None
                _ = self._db.execute(
                    "INSERT INTO player (id, settings, floor, paused) "
                    + "VALUES (1, ?, ?, ?)",
                    (player.settings, floor, int(player.paused)),
                )
            _ = self._db.execute("DELETE FROM playing")
            if playing is not None:
                _ = self._db.execute(
                    f"INSERT INTO playing (id, {ITEM}, position) "
                    + "VALUES (1, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (*_cells(playing), max(0.0, position)),
                )

    def resumable(self) -> Resumable | None:
        """The last session, if it did not end with a deliberate leave."""
        with self._lock:
            session = _one(
                self._db.execute(
                    "SELECT channel_id, guild_id, guild_name, channel_name, joined_at "
                    + "FROM session WHERE id = 1 AND left_at IS NULL"
                ),
                _SessionRow,
            )
            if session is None:
                return None
            playing = _one(
                self._db.execute(f"SELECT {ITEM}, position FROM playing WHERE id = 1"),
                _PlayingRow,
            )
            queued = _all(
                self._db.execute(f"SELECT {ITEM} FROM queue ORDER BY slot"),
                _QueuedRow,
            )
            player = _one(
                self._db.execute(
                    "SELECT settings, floor, paused FROM player WHERE id = 1"
                ),
                _PlayerRow,
            )
        return Resumable(
            channel=SavedChannel.model_validate(session._asdict()),
            playing=SavedItem.model_validate(playing._asdict()) if playing else None,
            position=playing.position if playing else 0.0,
            queue=tuple(SavedItem.model_validate(row._asdict()) for row in queued),
            joined_at=session.joined_at,
            player=SavedPlayer.model_validate(player._asdict()) if player else None,
        )

    def play_started(
        self,
        item: SavedItem,
        channel: SavedChannel | None,
        *,
        now: float | None = None,
    ) -> int:
        stamp = time.time() if now is None else now
        with self._lock, self._db:
            cursor = self._db.execute(
                "INSERT INTO plays (title, kind, detail, channel_id, channel_name, "
                + "guild_name, started_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    item.title,
                    item.kind,
                    item.detail,
                    channel.channel_id if channel else None,
                    channel.channel_name if channel else None,
                    channel.guild_name if channel else None,
                    stamp,
                ),
            )
            return int(cursor.lastrowid or 0)

    def play_ended(
        self, play_id: int, seconds: float, reason: str, *, now: float | None = None
    ) -> None:
        stamp = time.time() if now is None else now
        with self._lock, self._db:
            _ = self._db.execute(
                "UPDATE plays SET ended_at = ?, seconds = ?, reason = ? WHERE id = ?",
                (stamp, max(0.0, seconds), reason, play_id),
            )

    def forget(self, kind: str, detail: str) -> int:
        """Drop every play of one thing (a file, or anything that is not a file)."""
        with self._lock, self._db:
            cursor = self._db.execute(
                "DELETE FROM plays WHERE (kind = 'file') = ? AND detail = ?",
                (kind == "file", detail),
            )
        return max(0, cursor.rowcount)

    def forget_all(self) -> int:
        """Empty the report of what was played."""
        with self._lock, self._db:
            cursor = self._db.execute("DELETE FROM plays")
        return max(0, cursor.rowcount)

    def history(self, limit: int = 50) -> list[Played]:
        """The most recent plays, newest first."""
        with self._lock:
            rows = _all(
                self._db.execute(
                    "SELECT id, title, kind, detail, channel_name, guild_name, "
                    + "started_at, seconds, reason FROM plays "
                    + "ORDER BY started_at DESC, id DESC LIMIT ?",
                    (max(1, min(limit, 500)),),
                ),
                _PlayedRow,
            )
        return [Played.model_validate(row._asdict()) for row in rows]
