"""Progress is acted on at deadlines and events, not on a fixed beat.

Covers the player's review scheduler (`app/player/schedule.py`: when the next
look at playback is due, and how nudges coalesce) and the timeline's
started/stopped watcher that feeds it.
"""

from __future__ import annotations

import asyncio
import threading
import time

import pytest

from strawberry_remote.player import schedule
from strawberry_remote.player.schedule import (
    Review,
    earliest,
    milestone_delay,
    starvation_delay,
)
from strawberry_remote.settings.schema import Tuning


def test_a_healthy_buffer_cannot_starve_before_it_has_been_played_through():
    assert starvation_delay(10.0) == pytest.approx(9.5)
    assert starvation_delay(0.2) == 0.0
    assert starvation_delay(None) is None


PREFETCH_SECONDS = Tuning().prefetch
UPNEXT_SECONDS = Tuning().up_next


@pytest.mark.parametrize(
    ("remaining", "queued", "announced", "expected"),
    [
        (PREFETCH_SECONDS + 100, True, False, 100.0),
        (PREFETCH_SECONDS + 100, False, False, PREFETCH_SECONDS + 100 - UPNEXT_SECONDS),
        (
            (PREFETCH_SECONDS + UPNEXT_SECONDS) / 2,
            True,
            False,
            (PREFETCH_SECONDS - UPNEXT_SECONDS) / 2,
        ),
        (PREFETCH_SECONDS + 100, False, True, None),
        (1.0, True, True, None),
        (None, True, False, None),
    ],
    ids=[
        "prefetch-first",
        "announce-only-when-nothing-is-queued",
        "announce-nearer-than-prefetch",
        "nothing-left-to-announce",
        "both-done",
        "length-unknown",
    ],
)
def test_the_next_milestone_is_the_nearer_of_prefetch_and_the_announcement(
    remaining, queued, announced, expected
):
    delay = milestone_delay(
        remaining,
        queued=queued,
        announced=announced,
        prefetch=PREFETCH_SECONDS,
        up_next=UPNEXT_SECONDS,
    )
    assert delay == pytest.approx(expected)


def test_earliest_ignores_what_has_nothing_to_wait_for():
    assert earliest(None, 3.0, 1.5, None) == 1.5
    assert earliest(None, None) is None


async def until(predicate, timeout: float = 3.0) -> None:
    """Wait for `predicate` without a fixed sleep, so a slow machine is not a flake."""
    async with asyncio.timeout(timeout):
        while not predicate():
            await asyncio.sleep(0.005)


class Counter:
    def __init__(self, delays: list[float | None]) -> None:
        self.delays = delays
        self.times: list[float] = []

    def __call__(self) -> float | None:
        self.times.append(time.perf_counter())
        return self.delays.pop(0) if self.delays else None


async def test_a_review_runs_again_when_the_delay_it_asked_for_is_up():
    counter = Counter([0.1, None])
    review = Review(asyncio.get_running_loop(), counter)
    review.nudge()
    await until(lambda: len(counter.times) >= 2)
    assert counter.times[1] - counter.times[0] >= 0.09
    review.stop()


async def test_many_nudges_make_one_review():
    counter = Counter([None])
    review = Review(asyncio.get_running_loop(), counter)
    for _ in range(20):
        review.nudge()
    await asyncio.sleep(0.05)
    assert len(counter.times) == 1


async def test_a_review_that_nudges_itself_does_not_loop():
    review: Review | None = None
    runs = 0

    def again() -> float | None:
        nonlocal runs
        runs += 1
        assert review is not None
        review.nudge()
        return None

    review = Review(asyncio.get_running_loop(), again)
    review.nudge()
    await asyncio.sleep(0.1)
    assert runs == 1


async def test_an_event_from_a_thread_wakes_a_review_that_was_waiting_on_nothing():
    counter = Counter([None, None])
    review = Review(asyncio.get_running_loop(), counter)
    review.nudge()
    await until(lambda: len(counter.times) == 1)
    await asyncio.sleep(0.05)
    assert len(counter.times) == 1, "nothing was pending, so nothing may run"
    sent = time.perf_counter()
    threading.Thread(target=review.nudge_from_thread).start()
    await until(lambda: len(counter.times) == 2)
    assert counter.times[1] - sent < 0.5
    review.stop()


async def test_a_very_long_delay_is_capped_by_the_watchdog(monkeypatch):
    monkeypatch.setattr(schedule, "REVIEW_WATCHDOG_SECONDS", 0.05)
    counter = Counter([99.0, None])
    review = Review(asyncio.get_running_loop(), counter)
    review.nudge()
    await until(lambda: len(counter.times) >= 2)
    review.stop()


async def test_a_review_that_fails_is_logged_and_tried_again(monkeypatch, logs):
    monkeypatch.setattr(schedule, "REVIEW_WATCHDOG_SECONDS", 0.05)
    calls = 0

    def flaky() -> float | None:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("boom")
        return None

    review = Review(asyncio.get_running_loop(), flaky)
    review.nudge()
    await until(lambda: calls >= 2)
    assert any(
        e.level == "ERROR" and "review failed" in e.message for e in logs.records
    )
