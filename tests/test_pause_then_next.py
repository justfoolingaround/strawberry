"""A stream left paused by a stop must not hold the next item."""

import pytest

from .support.webui import join, until

pytestmark = pytest.mark.usefixtures("fast_time")


async def test_an_item_started_after_stopping_while_paused_plays(web, fake):
    http, controller = web
    await join(http, fake)
    await http.post("/api/queue", json={"file": "long.mp4"})
    await until(lambda: controller.state().status == "playing", "the first item")
    await http.post("/api/player/pause")
    assert controller.state().status == "paused"
    await http.post("/api/player/stop")
    await until(lambda: controller.state().status == "idle", "the stop")
    stage = controller._stages.stage
    assert stage is not None and not stage.playback.controls.paused, (
        "the idle picture is not sent while the stream is paused"
    )

    await http.post("/api/queue", json={"file": "first.mp4"})
    await until(lambda: controller.state().status == "playing", "the next item")
    await until(lambda: controller.state().position > 0.5, "the picture to move on")
    assert controller.state().status == "playing"
