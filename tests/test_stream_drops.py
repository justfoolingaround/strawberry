"""A Go Live stream that keeps dropping is reopened with growing waits, then let be.

The bug this catches: every drop reopened the stream at once, with no limit, so
a stream Discord kept closing was created and torn down in a tight loop forever.
"""

from __future__ import annotations

import pytest

from strawberry.app.player import controller as controller_module

from .support.webui import join, until

pytestmark = pytest.mark.usefixtures("fast_time")


def _creates(fake) -> int:
    return sum(1 for kind, _ in fake.stream_events if kind == "create")


async def _drop(controller) -> None:
    stage = controller._stages.stage
    assert stage is not None and stage.playback.lost is not None
    stage.playback.lost.set()
    await until(
        lambda: controller._stages.stage is not stage, "the dropped stream to close"
    )


async def test_a_stream_that_keeps_dropping_stops_with_the_item_kept(
    web, fake, monkeypatch, logs
):
    monkeypatch.setattr(controller_module, "REOPEN_BACKOFF_SECONDS", 0.05)
    http, controller = web
    await join(http, fake)
    await http.post("/api/queue", json={"file": "long.mp4"})
    for reopened in (2, 3):
        await until(lambda: controller.state().status == "playing", "playing")
        await until(lambda: controller.state().position >= 0.5, "a moment in")
        await _drop(controller)
        await until(lambda n=reopened: _creates(fake) == n, "the stream reopened")
    await until(lambda: controller.state().status == "playing", "playing")
    await until(lambda: controller.state().position >= 0.5, "a moment in")
    await _drop(controller)
    await until(lambda: controller.state().current is None, "playback stopped")
    assert _creates(fake) == 3, "the third drop in a row is not reopened"
    queue = controller.state().queue
    assert [i.title for i in queue] == ["long"], "kept for a press of play"
    assert controller._start_at[queue[0].id] > 0, "from where it got to"
    assert any("dropped 3 times" in e.message for e in logs.at("ERROR"))


async def test_a_skip_while_waiting_to_reopen_is_not_undone(
    web, fake, monkeypatch, logs
):
    monkeypatch.setattr(controller_module, "REOPEN_BACKOFF_SECONDS", 30.0)
    http, controller = web
    await join(http, fake)
    await http.post("/api/queue", json={"file": "long.mp4"})
    await http.post("/api/queue", json={"file": "first.mp4"})
    await until(lambda: controller.state().status == "playing", "playing")
    await _drop(controller)
    await http.post("/api/player/skip")
    await until(
        lambda: (
            controller.state().current is not None
            and controller.state().current.title == "first"
        ),
        "the next item, without waiting out the reopen",
        timeout=10.0,
    )
    said = [e.message for e in logs.records]
    assert "long: skip" in said
    assert "long: restage" not in said, "the skipped item was not reopened"
