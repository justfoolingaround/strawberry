"""The facts the web UI shows that came from the core: lengths, what to play
again, whether the next item is ready, and how the stream is holding up."""

from __future__ import annotations

import pytest

from strawberry_remote.core.media.source import container_seconds
from strawberry_remote.stats.health import HealthWatch
from tests.support.clock import Clock


def test_a_files_length_is_read_from_the_file(library):
    assert container_seconds(str(library / "long.mp4")) == pytest.approx(8.0, abs=0.5)


@pytest.mark.parametrize("name", ["junk.mp4", "missing.mp4"])
def test_something_that_is_not_media_has_no_length(tmp_path, name):
    (tmp_path / "junk.mp4").write_bytes(b"not a video")
    assert container_seconds(str(tmp_path / name)) is None


async def test_a_queued_file_carries_its_length_and_is_not_marked_ready_early(web):
    http, _ = web
    reply = (await http.post("/api/queue", json={"file": "long.mp4"})).json()
    queued = reply["queue"] + ([reply["current"]] if reply["current"] else [])
    assert queued and queued[0]["duration"] == pytest.approx(8.0, abs=0.5)
    assert (await http.get("/api/state")).json()["up_next_ready"] is not True


async def test_a_stream_that_has_not_started_has_no_health_reading(web):
    _, controller = web
    assert controller.state().health is None


def read_health(*, ready=True, buffering=False, drops=0, **link):
    watch = HealthWatch(Clock(1000.0))
    link = {"heartbeat_ms": 40.0, "missed_heartbeats": 0} | link
    return watch.read(ready=ready, buffering=buffering, drops=drops, **link)


@pytest.mark.parametrize(
    ("reading", "expected"),
    [
        ({}, "smooth"),
        ({"heartbeat_ms": 900.0}, "poor"),
        ({"missed_heartbeats": 3}, "poor"),
        ({"ready": False}, "poor"),
    ],
    ids=["clean", "slow-link", "silent-link", "gateway-down"],
)
def test_a_stream_is_smooth_unless_its_link_is_slow_silent_or_down(reading, expected):
    assert read_health(**reading) == expected


def test_buffering_or_a_run_of_drops_is_catching_up_and_it_recovers():
    clock = Clock(1000.0)
    watch = HealthWatch(clock)
    quiet = dict(ready=True, heartbeat_ms=40.0, missed_heartbeats=0)
    assert watch.read(buffering=True, drops=0, **quiet) == "catching_up"
    assert watch.read(buffering=False, drops=0, **quiet) == "smooth"
    clock.now += 1.0
    assert watch.read(buffering=False, drops=9, **quiet) == "catching_up"
    clock.now += 60.0
    assert watch.read(buffering=False, drops=9, **quiet) == "smooth", "old drops fade"
