"""The queue against a plain list: any run of operations must agree with it."""

from __future__ import annotations

from hypothesis import strategies as st
from hypothesis.stateful import RuleBasedStateMachine, invariant, rule

from strawberry_remote.models import Item
from strawberry_remote.queue.playlist import Entry, Playlist


def entry(item_id: str, *, titled: bool = False) -> Entry:
    return Entry(
        item=Item(id=item_id, title=item_id, kind="url", detail="", duration=None),
        target=item_id,
        resolve=True,
        titled=titled,
    )


def test_ids_are_handed_out_in_order_from_q1():
    playlist = Playlist()
    assert [playlist.new_id() for _ in range(3)] == ["q1", "q2", "q3"]


def test_items_join_the_back_unless_put_in_front():
    playlist = Playlist()
    playlist.add(entry("a"))
    playlist.add(entry("b"))
    playlist.add_many([entry("c"), entry("d")])
    playlist.add_many([entry("x"), entry("y")], front=True)
    assert [i.id for i in playlist.items()] == ["x", "y", "a", "b", "c", "d"]


def test_peek_shows_the_head_without_taking_it():
    playlist = Playlist()
    assert playlist.peek() is None
    playlist.add(entry("a"))
    playlist.add(entry("b"))
    head = playlist.peek()
    assert head is not None and head.item.id == "a"
    assert len(playlist) == 2


def test_a_title_is_learned_once_and_a_chosen_one_is_kept():
    playlist = Playlist()
    playlist.add(entry("a"))
    playlist.add(entry("b", titled=True))
    assert playlist.describe("a", "Real name", 61.5)
    (first, second) = playlist.items()
    assert (first.title, first.duration) == ("Real name", 61.5)
    assert not playlist.describe("a", "Other", None), "already named"
    assert not playlist.describe("b", "Other", None), "the person's own title"
    assert not playlist.describe("missing", "Other", None)
    assert (second.title, second.duration) == ("b", None)
    assert playlist.peek() is not None and playlist.peek().titled


class QueueMachine(RuleBasedStateMachine):
    def __init__(self) -> None:
        super().__init__()
        self.queue = Playlist()
        self.model: list[str] = []
        self.counter = 0

    def fresh(self, count: int = 1) -> list[Entry]:
        made = []
        for _ in range(count):
            self.counter += 1
            made.append(entry(f"n{self.counter}"))
        return made

    @rule(front=st.booleans())
    def add(self, front):
        (one,) = self.fresh()
        self.queue.add(one, front=front)
        self.model[0:0] = [one.item.id] if front else []
        if not front:
            self.model.append(one.item.id)

    @rule(count=st.integers(0, 4), front=st.booleans())
    def add_many(self, count, front):
        many = self.fresh(count)
        self.queue.add_many(many, front=front)
        ids = [e.item.id for e in many]
        self.model[0:0] = ids if front else []
        if not front:
            self.model.extend(ids)

    @rule()
    def pop_next(self):
        popped = self.queue.pop_next()
        expected = self.model.pop(0) if self.model else None
        assert (popped.item.id if popped else None) == expected

    @rule(data=st.data())
    def remove(self, data):
        pick = data.draw(st.sampled_from([*self.model, "absent"]))
        assert self.queue.remove(pick) is (pick in self.model)
        if pick in self.model:
            self.model.remove(pick)

    @rule(data=st.data(), to=st.integers(-2, 12))
    def move(self, data, to):
        pick = data.draw(st.sampled_from([*self.model, "absent"]))
        assert self.queue.move(pick, to) is (pick in self.model)
        if pick in self.model:
            self.model.remove(pick)
            self.model.insert(max(0, min(to, len(self.model))), pick)

    @rule()
    def clear(self):
        self.queue.clear()
        self.model.clear()

    @invariant()
    def agrees_with_the_list(self):
        assert [i.id for i in self.queue.items()] == self.model
        assert [e.item.id for e in self.queue.entries()] == self.model
        assert len(self.queue) == len(self.model)
        head = self.queue.peek()
        assert (head.item.id if head else None) == (
            self.model[0] if self.model else None
        )


TestQueue = QueueMachine.TestCase
