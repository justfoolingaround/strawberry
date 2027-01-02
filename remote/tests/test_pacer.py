"""The video pacer on a real event loop, and the real-time pacer on a fake clock."""

from __future__ import annotations

import asyncio
import itertools
import threading
import time
from collections.abc import Sized

import pytest

from strawberry_remote.core.media.pace import realtime
from strawberry_remote.core.media.pace.pacer import Pacer


async def collect(sent: Sized, count: int) -> None:
    """Wait until `count` packets went out, at most three seconds."""
    deadline = time.perf_counter() + 3
    while len(sent) < count and time.perf_counter() < deadline:
        await asyncio.sleep(0.005)


async def test_video_leaves_at_the_packet_interval_in_order():
    sent: list[tuple[float, bytes]] = []
    pacer = Pacer(
        asyncio.get_running_loop(),
        lambda p: sent.append((time.perf_counter(), p)),
        interval=0.01,
        burst=0.0,
    )
    pacer.start()
    for i in range(10):
        pacer.submit(bytes([i]), "video")
    await collect(sent, 10)
    await pacer.close()
    assert [p[0] for _, p in sent] == list(range(10))
    spread = sent[-1][0] - sent[0][0]
    assert 0.07 < spread < 0.2, f"10 packets at 10 ms took {spread * 1000:.0f} ms"


async def test_audio_never_overtakes_the_first_video_frame():
    """DAVE numbers frames as they are encrypted, and a receiver rejects every
    frame older than the first one it decrypted: audio sent while the first
    video frame was still being paced would cost that frame (the key frame)."""
    sent: list[bytes] = []
    pacer = Pacer(asyncio.get_running_loop(), sent.append, interval=0.01)
    pacer.start()
    for i in range(4):
        pacer.submit(b"v%d" % i, "video")
    pacer.submit(b"a", "audio")
    await collect(sent, 5)
    await pacer.close()
    assert sent == [b"v0", b"v1", b"v2", b"v3", b"a"]


async def test_audio_is_held_only_for_the_video_submitted_before_it():
    sent: list[bytes] = []
    pacer = Pacer(asyncio.get_running_loop(), sent.append, interval=0.01)
    pacer.start()
    pacer.submit(b"v0", "video")
    pacer.submit(b"a", "audio")
    pacer.submit(b"v1", "video")
    await collect(sent, 3)
    await pacer.close()
    assert sent == [b"v0", b"a", b"v1"]


async def test_audio_goes_out_at_once_once_the_first_frame_is_out():
    sent: list[bytes] = []
    pacer = Pacer(asyncio.get_running_loop(), sent.append, interval=0.05)
    pacer.start()
    pacer.submit(b"v0", "video")
    await collect(sent, 1)
    for _ in range(5):
        pacer.submit(b"v", "video")
    pacer.submit(b"a", "audio")
    await asyncio.sleep(0.02)
    assert b"a" in sent, "audio was held behind video it need not wait for"
    assert sent.count(b"v") < 5
    await pacer.close()


async def test_a_new_key_orders_the_next_audio_behind_video_again():
    sent: list[bytes] = []
    pacer = Pacer(asyncio.get_running_loop(), sent.append, interval=0.01)
    pacer.start()
    pacer.submit(b"v0", "video")
    await collect(sent, 1)
    pacer.arm_order()
    pacer.submit(b"v1", "video")
    pacer.submit(b"v2", "video")
    pacer.submit(b"a", "audio")
    await collect(sent, 4)
    await pacer.close()
    assert sent == [b"v0", b"v1", b"v2", b"a"]


async def test_audio_alone_and_reports_are_never_held():
    sent: list[bytes] = []
    pacer = Pacer(asyncio.get_running_loop(), sent.append, interval=0.05)
    pacer.start()
    pacer.submit(b"a1", "audio")
    pacer.submit(b"v", "video")
    pacer.submit(b"a2", "audio")
    pacer.submit(b"report", None)
    await asyncio.sleep(0.02)
    assert sent[0] == b"a1" and b"report" in sent
    await pacer.close()


async def test_a_stale_schedule_is_dropped_not_replayed():
    sent: list[tuple[float, bytes]] = []
    pacer = Pacer(
        asyncio.get_running_loop(),
        lambda p: sent.append((time.perf_counter(), p)),
        interval=0.005,
    )
    pacer.start()
    pacer._next_at = pacer.loop.time() - 5.0
    t0 = time.perf_counter()
    pacer.submit(b"x", "video")
    await collect(sent, 1)
    await pacer.close()
    assert sent[0][0] - t0 < 0.05
    assert pacer.dropped == 1


async def test_threads_can_submit_and_order_is_preserved():
    sent: list[bytes] = []
    pacer = Pacer(asyncio.get_running_loop(), sent.append, interval=0.0005)
    pacer.start()

    def worker():
        for i in range(200):
            pacer.submit(i.to_bytes(2, "big"), "video")

    thread = threading.Thread(target=worker)
    thread.start()
    thread.join()
    await collect(sent, 200)
    await pacer.close()
    assert [int.from_bytes(p, "big") for p in sent] == list(range(200))


async def test_close_discards_what_is_queued():
    sent: list[bytes] = []
    pacer = Pacer(asyncio.get_running_loop(), sent.append, interval=1.0)
    pacer.start()
    pacer.submit(b"1", "video")
    pacer.submit(b"2", "video")
    await asyncio.sleep(0.01)
    await pacer.close()
    await asyncio.sleep(0.05)
    assert sent == [b"1"]


@pytest.fixture
def fake_clock(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """The real-time pacer's clock, advanced only by its own sleeps and by the
    test. Returned as a one-item list holding the current time."""
    clock = [100.0]

    def sleep(seconds: float) -> None:
        clock[0] += seconds

    monkeypatch.setattr(realtime.time, "perf_counter", lambda: clock[0])
    monkeypatch.setattr(realtime.time, "sleep", sleep)
    return clock


def test_pacer_recovers_its_rate_after_a_resync(fake_clock: list[float]):
    """One stalled frame must not leave the loop running at half rate.

    The resync re-anchors the schedule; a high-water mark kept from before it
    made every later frame look early, so each tick slept a full interval.
    """
    pacer = realtime.RealtimePacer(30)
    for i in range(90):
        pacer.tick(i / 30)
        fake_clock[0] += 0.005
    fake_clock[0] += 0.5
    pacer.tick(3.0)
    start = fake_clock[0]
    ticks = sorted(
        [3.0 + i / 30 for i in range(1, 31)] + [3.0 + i / 50 for i in range(1, 51)]
    )
    for media in ticks:
        pacer.tick(media)
        fake_clock[0] += 0.002
    assert fake_clock[0] - start < 1.3, "a second of media took far longer"


def test_pacer_repays_the_debt_of_one_slow_frame(fake_clock: list[float]):
    """A key frame takes longer to encode than a frame interval; that is not a stall.

    Discarding the debt lost the time every time: the source ran at 27.9 fps
    against a 30 fps schedule and the sender reported 60 ms of new lag a second.
    """
    pacer = realtime.RealtimePacer(30)
    start = fake_clock[0]
    for i in range(90):
        pacer.tick(i / 30)
        fake_clock[0] += 0.075 if i == 30 else 0.005
    assert fake_clock[0] - start < 2.99, "the slow frame's time was never made up"


class StubLoop:
    """Only the clock the pacer reads, set by hand."""

    def __init__(self, now: float) -> None:
        self.now: float = now

    def time(self) -> float:
        return self.now


def test_only_a_schedule_further_behind_than_the_resync_is_abandoned():
    pacer = Pacer(StubLoop(100.0), lambda _: None, interval=0.25, resync=0.5)
    pacer.loop.now = 100.0
    pacer._enqueue(b"1", "video")
    assert pacer.dropped == 1, "the first packet starts a schedule from nothing"

    # the schedule now ends at 100.25; exactly `resync` behind is still on time
    pacer.loop.now = 100.75
    pacer._enqueue(b"2", "video")
    assert pacer.dropped == 1

    # past it, each abandoned schedule is counted
    pacer.loop.now = 200.0
    pacer._enqueue(b"3", "video")
    assert pacer.dropped == 2
    pacer.loop.now = 300.0
    pacer._enqueue(b"4", "video")
    assert pacer.dropped == 3


def _dues(pacer: Pacer, count: int) -> list[float]:
    """Queue `count` video packets at the stub clock's time; when each is due."""
    start = len(pacer._queue)
    for _ in range(count):
        pacer._enqueue(b"v", "video")
    return [due for due, _ in list(pacer._queue)[start:]]


def _gaps(dues: list[float]) -> list[float]:
    return [round(b - a, 9) for a, b in itertools.pairwise(dues)]


def test_a_key_frame_after_quiet_leaves_at_the_burst_rate():
    """A 166 KiB key frame paced at the steady rate took 170 ms on the Pi: every
    second the viewer's picture stalled behind it."""
    pacer = Pacer(StubLoop(100.0), lambda _: None, interval=0.01, burst=0.15)
    gaps = _gaps(_dues(pacer, 12))
    assert gaps == [0.0025] * 11


def test_sustained_video_is_held_to_the_steady_rate():
    pacer = Pacer(StubLoop(100.0), lambda _: None, interval=0.01, burst=0.15)
    dues = _dues(pacer, 500)
    gaps = _gaps(dues)
    assert gaps[-100:] == [0.01] * 100, "the burst never ended"
    assert dues[-1] - dues[0] >= 499 * 0.01 - 0.15, "ran faster than it banked"


@pytest.mark.parametrize(("quiet", "fast"), [(0.03, 4), (1.0, 19)])
def test_quiet_time_refills_the_bank_up_to_its_size(quiet: float, fast: int):
    pacer = Pacer(StubLoop(100.0), lambda _: None, interval=0.01, burst=0.15)
    spent = _dues(pacer, 500)
    pacer._queue.clear()
    pacer.loop.now = spent[-1] + 0.01 + quiet
    gaps = _gaps(_dues(pacer, 40))
    assert gaps.count(0.0025) == fast
    assert gaps[fast:] == [0.01] * (len(gaps) - fast)


async def test_closing_stops_the_sender_task_and_may_be_done_before_starting():
    loop = asyncio.get_running_loop()
    idle = Pacer(loop, lambda _: None)
    await idle.close()

    running = Pacer(loop, lambda _: None)
    before = asyncio.all_tasks()
    running.start()
    started = asyncio.all_tasks() - before
    assert len(started) == 1
    await running.close()
    await asyncio.sleep(0)
    assert all(task.done() for task in started), "the sender kept running"
