"""The bookkeeping file: what a restart can pick up, and what was played.

A snapshot is a property (anything saved comes back exactly); the schema
upgrade, restart and interrupted-play cases are examples against real files.
"""

import sqlite3
import threading

import pytest
import time_machine
from hypothesis import given, settings
from hypothesis import strategies as st

from strawberry_remote.resume.constants import SCHEMA_V1, SCHEMA_VERSION
from strawberry_remote.resume.ledger import Ledger
from strawberry_remote.resume.records import SavedChannel, SavedItem, SavedPlayer

HERE = SavedChannel(
    channel_id="c1", guild_id="g1", guild_name="Guild", channel_name="General"
)


def item(n: int, **overrides: object) -> SavedItem:
    fields: dict[str, object] = {
        "item_id": f"q{n}",
        "title": f"Song {n}",
        "kind": "file",
        "detail": f"a/{n}.mp4",
        "target": f"/m/{n}.mp4",
        "resolve": False,
        "titled": False,
    }
    return SavedItem.model_validate(fields | overrides)


def test_without_a_session_there_is_nothing_to_resume_and_snapshots_are_ignored():
    ledger = Ledger()
    assert ledger.resumable() is None
    ledger.snapshot(item(1), 5.0, [item(2)])
    assert ledger.resumable() is None


def test_a_session_that_was_not_left_can_be_resumed_with_its_queue_and_place():
    ledger = Ledger()
    ledger.joined(HERE, now=100.0)
    ledger.snapshot(item(1, resolve=True, titled=True), 42.5, [item(2), item(3)])
    saved = ledger.resumable()
    assert saved is not None
    assert saved.channel == HERE and saved.joined_at == 100.0
    assert saved.playing == item(1, resolve=True, titled=True)
    assert saved.position == 42.5
    assert [i.item_id for i in saved.queue] == ["q2", "q3"]


TEXT = st.text(st.characters(exclude_categories=["Cs"], exclude_characters="\x00"))
ITEMS = st.builds(
    SavedItem,
    item_id=TEXT,
    title=TEXT,
    kind=st.sampled_from(["file", "url"]),
    detail=TEXT,
    target=TEXT,
    resolve=st.booleans(),
    titled=st.booleans(),
)
PLACES = st.floats(0, 1e6, allow_nan=False)
NOW_PLAYING = st.none() | ITEMS


@settings(max_examples=60)
@given(
    first=st.tuples(NOW_PLAYING, PLACES, st.lists(ITEMS, max_size=5)),
    second=st.tuples(NOW_PLAYING, PLACES, st.lists(ITEMS, max_size=5)),
)
def test_each_snapshot_replaces_the_last_and_comes_back_exactly(first, second):
    ledger = Ledger()
    ledger.joined(HERE)
    ledger.snapshot(*first)
    ledger.snapshot(*second)
    saved = ledger.resumable()
    assert saved is not None
    playing, position, queue = second
    assert saved.playing == playing
    assert saved.position == (position if playing else 0.0), "a place needs an item"
    assert list(saved.queue) == queue


def test_leaving_on_purpose_is_respected_and_forgets_the_queue():
    ledger = Ledger()
    ledger.joined(HERE)
    ledger.snapshot(item(1), 5.0, [item(2)])
    ledger.left()
    assert ledger.resumable() is None
    ledger.snapshot(item(9), 1.0, [])
    assert ledger.resumable() is None


def test_joining_again_starts_a_session_with_nothing_queued():
    ledger = Ledger()
    ledger.joined(HERE)
    ledger.snapshot(item(1), 5.0, [item(2)])
    ledger.joined(
        SavedChannel(
            channel_id="c2",
            guild_id=None,
            guild_name="Direct message",
            channel_name="Alice",
        )
    )
    saved = ledger.resumable()
    assert saved.channel.channel_id == "c2" and saved.channel.guild_id is None
    assert saved.playing is None and saved.queue == ()


def test_a_snapshot_with_no_session_is_ignored():
    ledger = Ledger()
    ledger.snapshot(item(1), 5.0, [item(2)])
    assert ledger.resumable() is None


def test_it_survives_a_restart(tmp_path):
    path = tmp_path / "state" / "ledger.sqlite3"
    first = Ledger(path)
    first.joined(HERE)
    first.snapshot(item(1), 7.0, [item(2)])
    first.close()
    saved = Ledger(path).resumable()
    assert saved is not None and saved.position == 7.0


def test_plays_are_reported_newest_first_with_how_they_ended():
    ledger = Ledger()
    a = ledger.play_started(item(1), HERE, now=10.0)
    ledger.play_ended(a, 30.0, "finished", now=40.0)
    b = ledger.play_started(item(2), None, now=50.0)
    ledger.play_ended(b, 4.2, "skipped", now=54.2)
    rows = ledger.history()
    assert [r.title for r in rows] == ["Song 2", "Song 1"]
    assert rows[1].reason == "finished" and rows[1].seconds == 30.0
    assert rows[1].channel_name == "General" and rows[1].guild_name == "Guild"
    assert rows[0].channel_name is None
    assert len(ledger.history(limit=1)) == 1


def test_a_play_that_never_ended_is_marked_interrupted_on_the_next_start(tmp_path):
    path = tmp_path / "l.sqlite3"
    first = Ledger(path)
    first.play_started(item(1), HERE, now=1.0)
    first.close()
    rows = Ledger(path).history()
    assert rows[0].reason == "interrupted" and rows[0].seconds is None


def test_a_ledger_from_a_newer_version_is_not_touched(tmp_path):
    path = tmp_path / "l.sqlite3"
    Ledger(path).close()
    db = sqlite3.connect(path)
    db.execute(f"PRAGMA user_version = {SCHEMA_VERSION + 1}")
    db.commit()
    db.close()
    with pytest.raises(RuntimeError, match="newer version"):
        Ledger(path)


def test_how_the_player_was_set_comes_back_with_the_queue():
    ledger = Ledger()
    ledger.joined(HERE)
    player = SavedPlayer(
        settings='{"resolution": "360p"}', floor=(1280, 720, 60), paused=True
    )
    ledger.snapshot(item(1), 3.0, [item(2)], player)
    assert ledger.resumable().player == player
    ledger.snapshot(
        item(1), 4.0, [item(2)], SavedPlayer(settings="{}", floor=None, paused=False)
    )
    assert ledger.resumable().player == SavedPlayer(
        settings="{}", floor=None, paused=False
    )
    ledger.joined(HERE)
    assert ledger.resumable().player is None


def test_a_file_from_the_first_version_is_upgraded_and_keeps_what_it_held(tmp_path):

    path = tmp_path / "old.sqlite3"
    db = sqlite3.connect(path)
    db.executescript(SCHEMA_V1)
    db.execute(
        "INSERT INTO session VALUES (1, 'c1', 'g1', 'Guild', 'General', 5.0, NULL)"
    )
    db.execute(
        "INSERT INTO queue VALUES (0, 'q9', 'Old', 'file', 'o.mp4', '/o.mp4', 0, 0)"
    )
    db.execute("PRAGMA user_version = 1")
    db.commit()
    db.close()

    saved = Ledger(path).resumable()
    assert saved is not None and saved.channel.channel_id == "c1"
    assert [i.item_id for i in saved.queue] == ["q9"]
    assert saved.player is None
    db = sqlite3.connect(path)
    assert db.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION


NOW = 1_700_000_000.0


def test_what_happens_now_is_stamped_with_the_time_when_none_is_given():
    ledger = Ledger()
    with time_machine.travel(NOW, tick=False):
        ledger.joined(HERE)
        play = ledger.play_started(item(1), HERE)
    with time_machine.travel(NOW + 30, tick=False):
        ledger.play_ended(play, 30.0, "finished")
    with time_machine.travel(NOW + 60, tick=False):
        ledger.left()

    saved_at = ledger._db.execute(
        "SELECT joined_at, left_at FROM session WHERE id = 1"
    ).fetchone()
    assert saved_at == (NOW, NOW + 60)
    ended = ledger._db.execute("SELECT ended_at FROM plays").fetchone()
    assert ended == (NOW + 30,)
    (only,) = ledger.history()
    assert only.started_at == NOW and only.reason == "finished"


def test_a_play_remembers_where_it_was_or_that_it_was_nowhere():
    ledger = Ledger()
    elsewhere = ledger.play_started(item(1), None, now=1.0)
    here = ledger.play_started(item(2), HERE, now=2.0)
    by_id = {played.id: played for played in ledger.history()}
    assert (by_id[elsewhere].channel_name, by_id[elsewhere].guild_name) == (None, None)
    assert (by_id[here].channel_name, by_id[here].guild_name) == ("General", "Guild")
    assert by_id[here].seconds is None and by_id[here].reason is None
    assert elsewhere != here


@pytest.mark.parametrize(("given", "kept"), [(-5.0, 0.0), (0.0, 0.0), (0.5, 0.5)])
def test_time_played_is_never_negative(given, kept):
    ledger = Ledger()
    play = ledger.play_started(item(1), None, now=1.0)
    ledger.play_ended(play, given, "stopped", now=2.0)
    assert ledger.history()[0].seconds == kept


@pytest.mark.parametrize(
    ("asked", "returned"), [(0, 1), (-3, 1), (1, 1), (7, 7), (500, 500), (10_000, 500)]
)
def test_history_is_newest_first_and_between_one_and_five_hundred(asked, returned):
    ledger = Ledger()
    for n in range(520):
        ledger.play_started(item(n), None, now=float(n // 2))
    plays = ledger.history(asked)
    assert len(plays) == returned
    keys = [(p.started_at, p.id) for p in plays]
    assert keys == sorted(keys, reverse=True)
    assert plays[0].id == 520


def test_a_new_file_is_made_with_its_folders_and_kept_in_write_ahead_mode(tmp_path):
    path = tmp_path / "deep" / "er" / "ledger.db"
    ledger = Ledger(path)
    assert path.is_file()
    assert ledger._db.execute("PRAGMA journal_mode").fetchone() == ("wal",)
    assert ledger._db.execute("PRAGMA synchronous").fetchone() == (1,)
    assert ledger._db.execute("PRAGMA user_version").fetchone() == (SCHEMA_VERSION,)

    memory = Ledger()
    assert memory._db.execute("PRAGMA journal_mode").fetchone() == ("memory",)


def test_it_can_be_used_from_other_threads_than_the_one_that_opened_it():
    ledger = Ledger()
    failures: list[BaseException] = []

    def work() -> None:
        try:
            ledger.joined(HERE, now=1.0)
            ledger.snapshot(item(1), 2.0, [])
        except sqlite3.Error as exc:
            failures.append(exc)

    thread = threading.Thread(target=work)
    thread.start()
    thread.join()
    assert not failures
    assert ledger.resumable() is not None


def test_a_stamp_given_is_the_stamp_kept():
    ledger = Ledger()
    ledger.joined(HERE, now=111.0)
    play = ledger.play_started(item(1), HERE, now=222.0)
    ledger.play_ended(play, 3.0, "finished", now=333.0)
    ledger.left(now=444.0)
    db = ledger._db
    assert db.execute("SELECT joined_at, left_at FROM session").fetchone() == (
        111.0,
        444.0,
    )
    assert db.execute("SELECT started_at, ended_at FROM plays").fetchone() == (
        222.0,
        333.0,
    )


def test_a_play_keeps_the_channel_it_was_in_and_nothing_when_there_was_none():
    ledger = Ledger()
    ledger.play_started(item(1), HERE, now=1.0)
    ledger.play_started(item(2), None, now=2.0)
    rows = ledger._db.execute(
        "SELECT channel_id, guild_name FROM plays ORDER BY id"
    ).fetchall()
    assert rows == [("c1", "Guild"), (None, None)]


def test_history_shows_fifty_plays_unless_asked_for_another_number():
    ledger = Ledger()
    for n in range(60):
        ledger.play_started(item(n), None, now=float(n))
    assert len(ledger.history()) == 50


def test_forgetting_takes_out_every_play_of_one_thing_and_nothing_else():
    ledger = Ledger()
    for n, now in ((1, 10.0), (2, 20.0), (1, 30.0)):
        ledger.play_ended(
            ledger.play_started(item(n), None, now=now), 1.0, "finished", now=now + 1
        )
    link = ledger.play_started(item(3, kind="url", detail="a/1.mp4"), None, now=40.0)
    ledger.play_ended(link, 1.0, "finished", now=41.0)
    assert ledger.forget("file", "a/1.mp4") == 2
    assert [(r.kind, r.title) for r in ledger.history()] == [
        ("url", "Song 3"),
        ("file", "Song 2"),
    ]
    assert ledger.forget("file", "a/1.mp4") == 0
    assert ledger.forget_all() == 2
    assert ledger.history() == []
