"""What the ledger keeps and hands back."""

from typing import Annotated

from pydantic import BeforeValidator, Field

from strawberry_remote.common.models import Frozen

type Floor = tuple[int, int, int]


def _floor_from_text(stored: object) -> object:
    if not isinstance(stored, str):
        return stored
    try:
        width, height, fps = (int(part) for part in stored.split(","))
    except ValueError:
        return None
    return width, height, fps


class SavedChannel(Frozen):
    channel_id: str
    guild_id: str | None
    guild_name: str | None
    channel_name: str | None


class SavedItem(Frozen):
    item_id: str
    title: str
    kind: str
    detail: str
    target: str
    resolve: bool
    titled: bool


class SavedPlayer(Frozen):
    """How the player was set, apart from what it was playing."""

    settings: Annotated[str, Field(description="`Settings` as JSON")]
    floor: Annotated[
        Floor | None,
        BeforeValidator(_floor_from_text),
        Field(description='what "auto" quality had grown to: width, height, fps'),
    ]
    paused: bool


class Resumable(Frozen):
    """Where a session that was not ended on purpose got to."""

    channel: SavedChannel
    playing: SavedItem | None
    position: Annotated[float, Field(description="seconds into `playing`")]
    queue: tuple[SavedItem, ...]
    joined_at: float
    player: SavedPlayer | None = None


class Played(Frozen):
    id: int
    title: str
    kind: str
    detail: str
    channel_name: str | None
    guild_name: str | None
    started_at: float
    seconds: float | None
    reason: str | None
