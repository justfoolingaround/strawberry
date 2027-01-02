"""The read-ahead buffer: backpressure, history, and moving within it."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable

import pytest
from hypothesis import given
from hypothesis import strategies as st

from strawberry_remote.core.media.source.buffer import FrameBuffer


def _fill(
    buffer: FrameBuffer[str], count: int, *, step: float = 0.1, key_every: int = 5
):
    for n in range(count):
        buffer.put(n * step, f"f{n}", key=n % key_every == 0)


def _background(target: Callable[[], object]) -> None:
    threading.Thread(target=target, daemon=True).start()


def _wait_for(condition: Callable[[], bool], timeout: float = 3.0) -> bool:
    deadline = time.monotonic() + timeout
    while not condition():
        if time.monotonic() > deadline:
            return False
        time.sleep(0.005)
    return True


@given(count=st.integers(0, 60))
def test_items_come_out_in_order_then_the_end(count: int):
    buffer = FrameBuffer[str](rate=10, ahead=10)
    _fill(buffer, count)
    buffer.end()
    assert [t.payload for t in buffer.iter_timed()] == [f"f{n}" for n in range(count)]


def test_a_full_buffer_makes_the_producer_wait_instead_of_discarding():
    buffer = FrameBuffer[str](rate=10, ahead=1)
    done = threading.Event()

    def produce():
        _fill(buffer, 30)
        buffer.end()
        done.set()

    _background(produce)
    assert _wait_for(lambda: buffer.buffered_ahead == 10)
    assert not done.wait(0.1), "the producer ran past the limit"
    got = [t.payload for t in buffer.iter_timed()]
    assert got == [f"f{n}" for n in range(30)]
    assert buffer.dropped == 0


@given(
    count=st.integers(0, 80),
    rate=st.integers(1, 30),
    ahead=st.floats(0.1, 3.0),
)
def test_live_mode_keeps_the_newest_and_counts_what_it_dropped(
    count: int, rate: int, ahead: float
):
    buffer = FrameBuffer[str](rate=rate, ahead=ahead, drop_oldest=True)
    limit = max(2, round(rate * ahead))
    _fill(buffer, count)
    buffer.end()
    got = [t.payload for t in buffer.iter_timed()]
    assert len(got) == min(count, limit)
    assert buffer.dropped == count - len(got)
    assert got == [f"f{n}" for n in range(count - len(got), count)]


def test_a_starving_peer_lets_the_producer_run_past_its_limit():
    lock = threading.Condition()
    video = FrameBuffer[str](rate=10, ahead=1, lock=lock)
    audio = FrameBuffer[str](rate=10, ahead=1, lock=lock)
    video.pair(audio)
    done = threading.Event()
    _background(lambda: (_fill(video, 25), done.set()))
    assert done.wait(2)
    assert video.buffered_ahead == 25
    video.stop()


def test_a_buffer_is_complete_once_nothing_more_can_come_in_unread():
    """What lets the buffering screen stop waiting: the end, a failure, or a
    buffer so full that the producer waits (a live buffer never fills)."""
    buffer = FrameBuffer[str](rate=10, ahead=1)
    _fill(buffer, 9)
    assert not buffer.complete
    _fill(buffer, 1)
    assert buffer.complete, "a put would wait now"
    _ = buffer.get()
    assert not buffer.complete, "reading made room"
    ended = FrameBuffer[str](rate=10, ahead=1)
    ended.end()
    failed = FrameBuffer[str](rate=10, ahead=1)
    failed.fail(RuntimeError("gone"))
    stopped = FrameBuffer[str](rate=10, ahead=1)
    stopped.stop()
    assert ended.complete and failed.complete and stopped.complete
    live = FrameBuffer[str](rate=10, ahead=1, drop_oldest=True)
    _fill(live, 20)
    assert not live.complete


def test_a_full_buffer_with_a_starving_peer_is_complete_only_at_the_hard_limit():
    lock = threading.Condition()
    video = FrameBuffer[str](rate=10, ahead=1, lock=lock)
    audio = FrameBuffer[str](rate=10, ahead=1, lock=lock)
    video.pair(audio)
    _fill(video, 39)
    assert not video.complete, "the producer may still run on for the peer"
    _fill(video, 1)
    assert video.complete


def test_stop_releases_a_blocked_producer_and_reader():
    full = FrameBuffer[str](rate=10, ahead=1)
    empty = FrameBuffer[str](rate=10, ahead=1)
    finished: list[str] = []
    _background(lambda: (_fill(full, 100), finished.append("producer")))
    _background(lambda: (empty.get(), finished.append("reader")))
    assert _wait_for(lambda: full.buffered_ahead == 10)
    full.stop()
    empty.stop()
    assert _wait_for(lambda: len(finished) == 2)
    assert sorted(finished) == ["producer", "reader"]


def test_history_is_kept_behind_the_reader_and_trimmed():
    buffer = FrameBuffer[str](rate=10, ahead=10, behind=1)
    _fill(buffer, 40)
    for _ in range(30):
        _ = buffer.get()
    assert buffer.oldest == pytest.approx(2.0)
    assert buffer.buffered_until == pytest.approx(3.9)


@given(
    target=st.floats(0.0, 4.0),
    snap=st.floats(0.0, 2.0),
    key_every=st.integers(1, 15),
)
def test_plan_picks_the_nearest_keyframe_within_reach(
    target: float, snap: float, key_every: int
):
    buffer = FrameBuffer[str](rate=10, ahead=10, behind=10)
    _fill(buffer, 40, key_every=key_every)
    keys = [n * 0.1 for n in range(0, 40, key_every)]
    landing = buffer.plan(target, snap=snap)
    within = [k for k in keys if abs(k - target) <= snap]
    if not within:
        assert landing is None
        return
    assert landing is not None
    nearest = min(abs(k - target) for k in within)
    assert abs(landing.pts - target) == pytest.approx(nearest, abs=1e-5)
    assert any(landing.pts == pytest.approx(k) for k in keys)


def test_plan_prefers_the_earlier_keyframe_on_a_tie():
    buffer = FrameBuffer[str](rate=10, ahead=10, behind=10)
    _fill(buffer, 40, key_every=10)
    assert buffer.plan(2.5, snap=1.0).pts == pytest.approx(2.0)


def test_moving_back_replays_from_the_history_without_loss():
    buffer = FrameBuffer[str](rate=10, ahead=10, behind=10)
    _fill(buffer, 40, key_every=10)
    for _ in range(35):
        _ = buffer.get()
    landing = buffer.plan(1.1, snap=1.0)
    assert landing and buffer.move_to(landing)
    first = buffer.get()
    assert first.pts == pytest.approx(1.0) and first.key
    assert buffer.get().pts == pytest.approx(1.1)


def test_audio_lands_at_the_video_time():
    audio = FrameBuffer[str](rate=50, ahead=10, behind=10)
    for n in range(500):
        audio.put(n * 0.02, f"a{n}")
    landing = audio.plan_at(3.0)
    assert landing and landing.pts == pytest.approx(3.0)
    assert audio.move_to(landing) and audio.get().pts == pytest.approx(3.0)


def test_a_landing_that_was_trimmed_away_is_refused():
    buffer = FrameBuffer[str](rate=10, ahead=10, behind=1)
    _fill(buffer, 20, key_every=5)
    landing = buffer.plan(0.5, snap=0.5)
    assert landing
    for _ in range(20):
        _ = buffer.get()
    assert not buffer.move_to(landing)


def test_a_reader_told_to_let_go_takes_nothing_even_when_something_waits():
    """The bug this catches: an entry waiting was handed out before the reader's
    cancellation was checked, so a stale sender ate the new run's first picture."""
    from strawberry_remote.core.media.source.cancel import ReadCancelled, give_up_when

    buffer = FrameBuffer[str](rate=10, ahead=10)
    buffer.put(0.0, "first")
    with give_up_when(lambda: True), pytest.raises(ReadCancelled):
        _ = buffer.get()
    entry = buffer.get()
    assert entry is not None and entry.payload == "first", "it is still there"
