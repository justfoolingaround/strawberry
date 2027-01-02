"""One runner works through the queue: none is lost, and none undoes another."""

from __future__ import annotations

import asyncio

import pytest

from .support.webui import join, until

pytestmark = pytest.mark.usefixtures("fast_time")


def _queue_now(controller, name: str) -> None:
    """Queue a file without yielding to the event loop, as a command does."""
    controller.playlist.add(controller._intake.file(name, None))
    controller._kick()


async def test_what_is_queued_while_the_queue_winds_down_is_played(
    web, fake, monkeypatch
):
    """The bug this catches: an item queued while the last one's stream closed
    found the old runner still there and was left in the queue, unplayed."""
    http, controller = web
    controller.settings = controller.settings.model_copy(update={"keep_open": False})
    real_close = controller._stages.close
    closing, go_on = asyncio.Event(), asyncio.Event()

    async def slow_close() -> None:
        closing.set()
        await go_on.wait()
        await real_close()

    await join(http, fake)
    await http.post("/api/queue", json={"file": "first.mp4"})
    await until(lambda: controller.state().status == "playing", "playing")
    monkeypatch.setattr(controller._stages, "close", slow_close)
    try:
        await asyncio.wait_for(closing.wait(), 20)
        assert controller._runner is not None, "still winding down"
        _queue_now(controller, "shows/second.mp4")
    finally:
        go_on.set()
    await until(
        lambda: (
            controller.state().current is not None
            and controller.state().current.title == "second"
        ),
        "the late item to play",
    )


async def test_a_runner_stopped_for_a_new_one_leaves_the_new_one_be(web, fake):
    """The bug this catches: the stopped runner's clean-up ran after the next
    one had started and cleared what it was playing."""
    http, controller = web
    await join(http, fake)
    await http.post("/api/queue", json={"file": "long.mp4"})
    await until(lambda: controller.state().status == "playing", "playing")
    stopping = asyncio.create_task(controller.stop())
    await asyncio.sleep(0)  # the stop has let go of the runner, not yet seen it end
    _queue_now(controller, "first.mp4")
    await stopping
    await until(lambda: controller.state().status == "playing", "the new item playing")
    current = controller.state().current
    assert current is not None and current.title == "first"
