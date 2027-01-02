"""The queue: what plays next, and the operations the UI performs on it."""

import itertools
from typing import Annotated, final

from strawberry_remote.common.models import Frozen
from strawberry_remote.models import Item


class Entry(Frozen):
    """A queued item and what it is played from."""

    item: Item
    target: str
    resolve: bool
    titled: Annotated[
        bool, "whether the title came from the person: if not, the source may name it"
    ] = False

    @property
    def auto(self) -> bool:
        return self.item.auto


@final
class Playlist:
    def __init__(self) -> None:
        self._entries: list[Entry] = []
        self._ids = itertools.count(1)

    def new_id(self) -> str:
        return f"q{next(self._ids)}"

    def __len__(self) -> int:
        return len(self._entries)

    def entries(self) -> list[Entry]:
        return list(self._entries)

    def items(self) -> list[Item]:
        return [entry.item for entry in self._entries]

    def _drop_guesses(self) -> None:
        """Anything added replaces autoplay's guess of what is next: there is at
        most one guess, and never one in front of what a person chose."""
        self._entries = [e for e in self._entries if not e.auto]

    def add(self, entry: Entry, *, front: bool = False) -> None:
        self._drop_guesses()
        if front:
            self._entries.insert(0, entry)
        else:
            self._entries.append(entry)

    def peek(self) -> Entry | None:
        return self._entries[0] if self._entries else None

    def describe(self, item_id: str, title: str, duration: float | None) -> bool:
        """Give a queued item the name and length its page turned out to have."""
        for index, entry in enumerate(self._entries):
            if entry.item.id == item_id and not entry.titled:
                item = entry.item.model_copy(
                    update={"title": title, "duration": duration}
                )
                self._entries[index] = entry.model_copy(
                    update={"item": item, "titled": True}
                )
                return True
        return False

    def add_many(self, entries: list[Entry], *, front: bool = False) -> None:
        self._drop_guesses()
        if front:
            self._entries[0:0] = entries
        else:
            self._entries.extend(entries)

    def pop_next(self) -> Entry | None:
        return self._entries.pop(0) if self._entries else None

    def remove(self, item_id: str) -> bool:
        for index, entry in enumerate(self._entries):
            if entry.item.id == item_id:
                del self._entries[index]
                return True
        return False

    def move(self, item_id: str, to: int) -> bool:
        """Put an item at index `to` (clamped into the queue)."""
        for index, entry in enumerate(self._entries):
            if entry.item.id == item_id:
                _ = self._entries.pop(index)
                self._entries.insert(max(0, min(to, len(self._entries))), entry)
                return True
        return False

    def clear(self) -> None:
        self._entries.clear()
