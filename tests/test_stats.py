"""The developer statistics: rates from totals, latency from heartbeats, and a
real stream's numbers moving as it plays."""

from __future__ import annotations

import asyncio
import time

import pytest

from strawberry.app.stats.constants import LAG_INTERVAL_SECONDS
from strawberry.app.stats.process import LoopLag, ProcessMeter
from strawberry.app.stats.sampler import RateMeter, Totals
from strawberry.core.transport.state import HeartbeatStats
from tests.support.clock import Clock

from .support.webui import join, until


def test_rates_are_what_arrived_between_two_readings():
    clock = Clock()
    meter = RateMeter(clock)
    first = meter.read(Totals(0, 0, 0))
    assert first.fps == 0 and first.frames == 0
    clock.now += 2.0
    second = meter.read(Totals(60, 120, 250_000))
    assert second.fps == 30.0 and second.packets_per_second == 60.0
    assert second.kbps == 1000.0
    assert (second.frames, second.packets, second.bytes) == (60, 120, 250_000)


def test_a_reading_inside_a_second_repeats_the_last_rates():
    clock = Clock()
    meter = RateMeter(clock)
    _ = meter.read(Totals(0, 0, 0))
    clock.now += 1.0
    rated = meter.read(Totals(30, 30, 3000))
    clock.now += 0.1
    again = meter.read(Totals(33, 33, 3300))
    assert again.fps == rated.fps and again.frames == 33


def test_a_new_connection_does_not_make_a_negative_rate():
    clock = Clock()
    meter = RateMeter(clock)
    _ = meter.read(Totals(500, 500, 5000))
    clock.now += 2.0
    fresh = meter.read(Totals(10, 10, 100))
    assert fresh.fps == 0.0 and fresh.frames == 10


def test_heartbeat_latency_is_the_time_from_beat_to_ack():
    clock = Clock()
    beat = HeartbeatStats(clock)
    beat.ack()
    assert beat.reading().last_ms is None, "an ack nobody asked for counts for nothing"
    beat.beat()
    clock.now += 0.040
    beat.ack()
    beat.beat()
    clock.now += 0.100
    beat.ack()
    reading = beat.reading()
    assert (reading.sent, reading.acked) == (2, 2)
    assert reading.last_ms == pytest.approx(100.0)
    assert reading.worst_ms == pytest.approx(100.0)
    assert 40.0 < reading.average_ms < 100.0


def test_cpu_is_the_share_of_the_wall_clock_this_process_used():
    wall, cpu = Clock(), Clock()
    meter = ProcessMeter(LoopLag(), wall, cpu)
    wall.now += 2.0
    cpu.now += 1.0
    reading = meter.read()
    assert reading.cpu_percent == 50.0 and reading.threads >= 1


async def test_a_blocked_event_loop_shows_as_lag():
    lag = LoopLag()
    lag.start(asyncio.get_running_loop())
    await asyncio.sleep(0.3)
    _ = lag.take_worst_ms()
    time.sleep(0.6)
    await asyncio.sleep(0.3)
    worst = lag.take_worst_ms()
    lag.stop()
    interval_ms = LAG_INTERVAL_SECONDS * 1000
    assert 600 - interval_ms - 50 <= worst <= 700, f"a 600 ms block read {worst:.0f} ms"
    assert lag.take_worst_ms() == 0.0, "reading resets it"


async def test_the_stats_route_needs_a_login(web):
    http, _ = web
    http.cookies.clear()
    assert (await http.get("/api/stats")).status_code == 401


async def test_idle_statistics_say_so_without_inventing_numbers(web):
    http, _ = web
    reply = await http.get("/api/stats")
    assert reply.status_code == 200
    stats = reply.json()
    assert stats["streaming"] is False and stats["stream"] is None
    assert stats["video"]["frames"] == 0 and stats["latency"]["media_ms"] is None
    assert stats["process"]["threads"] >= 1


async def test_a_playing_stream_reports_frames_rates_and_its_size(web, fake):
    http, controller = web
    await join(http, fake)
    await http.post("/api/queue", json={"file": "long.mp4"})
    await until(lambda: controller.state().position > 1.0, "frames to flow")

    async def reading():
        return (await http.get("/api/stats")).json()

    first = await reading()
    assert first["streaming"] and first["connected"]
    assert first["stream"]["width"] > 0 and first["stream"]["codec"]
    assert first["video"]["frames"] > 0 and first["audio"]["frames"] > 0
    await asyncio.sleep(1.2)
    second = await reading()
    assert second["video"]["frames"] > first["video"]["frames"]
    assert second["video"]["fps"] > 0 and second["video"]["kbps"] > 0
    assert second["buffer"]["seconds_ahead"] is not None
    assert second["latency"]["media_kind"] == "stream"
