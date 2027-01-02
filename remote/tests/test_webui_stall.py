"""A starved stream shows a buffering screen and picks the item up again."""

from __future__ import annotations

import asyncio

import pytest
from strawberry_cord import Playback
from strawberry_cord_testing.media import make_clip

from strawberry_remote.player import controller as controller_module
from strawberry_remote.quality.buffering import Buffering
from strawberry_remote.settings.schema import Tuning

from .support.slow import SlowServer
from .support.webui import join, until

NEED = 1_000_000


class Weather:
    """Starvation that the test turns on and off."""

    def __init__(self) -> None:
        self.starving = False
        self.complete = False

    def starved(self, buffered_until: float | None, position: float) -> bool:
        return self.starving

    def reading(self, have: int, rate: float, bitrate: int) -> Buffering:
        return Buffering(have=have, need=NEED, eta=4.0 if self.starving else 0.0)


@pytest.fixture
def weather(monkeypatch):
    weather = Weather()
    monkeypatch.setattr(controller_module, "starved", weather.starved)
    monkeypatch.setattr(controller_module, "reading", weather.reading)
    monkeypatch.setattr(
        Playback,
        "buffer_complete",
        property(lambda _playback: weather.complete),
    )
    return weather


async def playing(http, controller, fake):
    controller.tuning = Tuning(stall_after=0.3)
    await join(http, fake)
    reply = await http.post("/api/queue", json={"file": "long.mp4"})
    assert reply.status_code in (200, 201, 204), reply.text
    await until(lambda: controller.state().current is not None, "the item")
    await until(
        lambda: controller._playback is not None and controller._playback.started,
        "frames",
    )
    return controller._playback


async def test_a_short_dip_is_ignored_but_sustained_starvation_buffers_and_resumes(
    web, fake, weather, logs
):
    http, controller = web
    playback = await playing(http, controller, fake)

    weather.starving = True
    await until(lambda: controller.state().buffering is not None, "the reading")
    weather.starving = False
    await until(lambda: controller.state().buffering is None, "recovery")
    assert not playback.stalled, "a short dip does not interrupt the stream"
    at_start = playback.position

    weather.starving = True
    await until(lambda: playback.stalled, "the stall", timeout=10)
    state = controller.state()
    assert state.buffering is not None and state.buffering.eta == 4.0
    assert state.current is not None, "the item stays the current one"
    held = playback.position
    assert held >= at_start

    weather.starving = False
    await until(lambda: not playback.stalled, "the resume", timeout=10)
    await until(lambda: controller.state().buffering is None, "the screen gone")
    assert controller.state().current is not None
    assert playback.position >= held - 1.0, "resumed near where it stopped"
    assert any("starved:" in e.message for e in logs.records)


async def test_skipping_during_a_stall_ends_it_and_plays_on(web, fake, weather):
    http, controller = web
    playback = await playing(http, controller, fake)
    await http.post("/api/queue", json={"file": "first.mp4"})
    weather.starving = True
    await until(lambda: playback.stalled, "the stall", timeout=10)
    weather.starving = False
    reply = await http.post("/api/player/skip")
    assert reply.status_code in (200, 204), reply.text
    await until(
        lambda: (
            controller.state().current is not None
            and controller.state().current.title == "first"
        ),
        "the next item",
        timeout=20,
    )
    assert controller.state().buffering is None


async def test_a_buffer_that_can_take_no_more_ends_the_buffering_screen(
    web, fake, weather, logs
):
    """The bug this catches: the screen waited for seconds of bytes that could
    never come (the source had ended or failed behind it, or a low bitrate had
    filled the buffer), so it stayed up for good."""
    http, controller = web
    playback = await playing(http, controller, fake)
    weather.starving = True
    await until(lambda: playback.stalled, "the stall", timeout=10)
    weather.complete = True
    await until(lambda: not playback.stalled, "the resume", timeout=10)
    assert weather.starving, "resumed with the bytes still short"
    await until(lambda: controller.state().buffering is None, "the screen gone")
    assert any("nothing more will come" in e.message for e in logs.records)
    stalls = controller._stalls
    await asyncio.sleep(1.0)  # several stall_after: starved, but nothing to wait for
    assert controller._stalls == stalls, "the buffering screen came back"


async def test_a_source_that_stops_giving_buffers_and_carries_on_when_it_gives_again(
    web, fake, tmp_path
):
    """Nothing made up: the player's own numbers bring the screen up and down."""
    http, controller = web
    controller.tuning = Tuning(stall_after=0.5)
    # Silent: the sound of a made clip comes after all its pictures, so none would arrive.
    clip = make_clip(tmp_path / "far.mkv", seconds=40.0, audio=False)
    async with SlowServer(clip, given=clip.stat().st_size // 5) as server:
        await join(http, fake)
        reply = await http.post("/api/queue", json={"url": server.url})
        assert reply.status_code in (200, 201, 204), reply.text
        await until(
            lambda: controller.state().buffering is not None, "the reading", timeout=40
        )
        playback = controller._playback
        await until(lambda: playback.stalled, "the screen", timeout=10)
        held = playback.position
        assert 2.0 < held < 20.0
        await asyncio.sleep(1.0)
        assert playback.stalled, "nothing has come: nothing to go back to"
        server.flowing.set()
        await until(lambda: not playback.stalled, "the resume", timeout=15)
        await until(lambda: playback.position > held + 1.0, "it to play on")
        assert playback.position < held + 10.0, "nothing was skipped"
        assert controller.state().buffering is None
