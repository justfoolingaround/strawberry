"""The web UI end to end: playing, seeking, prefetch, quality and the stream."""

from __future__ import annotations

import asyncio

import pytest

from strawberry.app.models import Settings

from .support.media import make_clip
from .support.webui import join, until

pytestmark = pytest.mark.usefixtures("fast_time")


async def _collect(queue, into):
    """Keep what the controller pushes: its backlog drops the oldest unread."""
    while True:
        into.append(await queue.get())


async def test_a_queue_plays_through_advances_and_keeps_the_stream_open(web, fake):
    http, controller = web
    await join(http, fake)
    pushed: list = []
    collecting = asyncio.create_task(_collect(controller.subscribe(), pushed))
    await http.post("/api/queue", json={"file": "first.mp4"})
    await http.post("/api/queue", json={"file": "shows/second.mp4"})
    await until(lambda: controller.state().current is not None, "the first item")
    state = controller.state()
    assert state.current.title == "first"
    assert [i.title for i in state.queue] == ["second"]
    await until(lambda: controller.state().status == "playing", "playing")
    stage = controller._stages.stage
    assert stage is not None and controller.state().live
    await until(
        lambda: (
            controller.state().current and controller.state().current.title == "second"
        ),
        "advance to the second item",
        timeout=30,
    )
    assert controller._stages.stage is stage, "no new stream between items"
    await until(
        lambda: controller.state().status == "idle" and not controller.state().queue,
        "the queue to drain",
        timeout=30,
    )
    assert controller.state().current is None
    assert controller.state().live and controller._stages.stage is stage
    await until(lambda: stage.playback.started, "the slate to be sending")
    assert [k for k, _ in fake.stream_events if k == "create"] == ["create"]
    collecting.cancel()
    sent = [m for m in pushed if m["type"] == "notice"]
    kinds = [m["kind"] for m in sent]
    assert kinds[:2] == ["queued", "queued"] and "upnext" in kinds
    upnext = next(m for m in sent if m["kind"] == "upnext")
    assert (upnext["title"], upnext["message"]) == ("Up next", "second")


async def test_pause_seek_skip_and_stop(web, fake):
    http, controller = web
    await join(http, fake)
    await http.post("/api/queue", json={"file": "long.mp4"})
    await http.post("/api/queue", json={"file": "first.mp4"})
    await until(lambda: controller.state().status == "playing", "playing")
    state = controller.state()
    assert state.seekable and state.duration and 7.5 < state.duration < 8.5

    paused = (await http.post("/api/player/pause")).json()
    assert paused["status"] == "paused"
    frozen = paused["position"]
    await asyncio.sleep(0.5)
    assert controller.state().position == pytest.approx(frozen, abs=0.05)

    sought = (await http.post("/api/player/seek", json={"position": 5.0})).json()
    assert sought["position"] == pytest.approx(5.0, abs=0.1)
    assert sought["status"] == "paused"
    relative = (await http.post("/api/player/seek", json={"delta": -2})).json()
    assert relative["position"] == pytest.approx(3.0, abs=0.1)
    bad = await http.post("/api/player/seek", json={"position": 1, "delta": 1})
    assert bad.status_code == 422

    resumed = (await http.post("/api/player/resume")).json()
    assert resumed["status"] in ("playing", "connecting")
    await until(lambda: controller.state().position > 3.8, "playback to advance", 6)

    await http.post("/api/player/skip")
    await until(
        lambda: (
            controller.state().current and controller.state().current.title == "first"
        ),
        "skip to the next item",
    )

    stopped = (await http.post("/api/player/stop")).json()
    assert stopped["status"] == "idle" and stopped["current"] is None


async def test_leaving_stops_playback_closes_the_stream_and_keeps_the_queue(web, fake):
    http, controller = web
    await join(http, fake)
    await http.post("/api/queue", json={"file": "long.mp4"})
    await http.post("/api/queue", json={"file": "first.mp4"})
    await until(lambda: controller.state().status == "playing", "playing")
    assert controller.state().live
    left = (await http.post("/api/voice/leave")).json()
    assert left["channel"] is None and left["status"] == "idle"
    assert [i["title"] for i in left["queue"]] == ["first"]
    assert not controller.state().live
    await join(http, fake)
    await until(lambda: controller.state().current is not None, "resumed queue")
    assert controller.state().current.title == "first"


async def test_a_file_that_will_not_open_is_reported_and_skipped(web, fake, library):
    http, controller = web
    (library / "broken.mp4").write_bytes(b"not a video at all")
    await join(http, fake)
    await http.post("/api/queue", json={"file": "broken.mp4"})
    await http.post("/api/queue", json={"file": "first.mp4"})
    await until(
        lambda: (
            controller.state().current and controller.state().current.title == "first"
        ),
        "the item after the broken one",
        timeout=30,
    )


async def test_loading_is_reported_stage_by_stage(web, fake, monkeypatch):
    """The UI's spinner text: what is happening while nothing is playing yet."""
    import time as _time

    import strawberry.app.player.prefetch as module

    real = module.open_source

    def slow(target, **kwargs):
        _time.sleep(0.5)
        return real(target, **kwargs)

    monkeypatch.setattr(module, "open_source", slow)
    http, controller = web
    await join(http, fake)
    queue = controller.subscribe()
    await http.post("/api/queue", json={"file": "first.mp4"})
    seen: list[tuple[str, str | None]] = []
    deadline = asyncio.get_running_loop().time() + 20
    while asyncio.get_running_loop().time() < deadline:
        message = await asyncio.wait_for(queue.get(), 5)
        if message["type"] != "state":
            continue
        state = message["state"]
        seen.append((state["status"], state["phase"]))
        if state["status"] == "playing" and state["phase"] is None:
            break
    phases = [phase for status, phase in seen if status == "connecting"]
    assert phases[0] == "Opening the file..."
    assert "Connecting to Discord..." in phases
    assert all(phase is None for status, phase in seen if status != "connecting")
    assert seen[-1] == ("playing", None)


async def test_a_seek_shows_as_seeking_until_frames_flow(web, fake, monkeypatch):
    import threading

    from strawberry.core.playback.clock.timeline import Timeline

    http, controller = web
    await join(http, fake)
    await http.post("/api/queue", json={"file": "long.mp4"})
    await until(lambda: controller.state().status == "playing", "playing")

    let_the_run_begin = threading.Event()
    begin_run = Timeline.begin_run

    def held(self):
        _ = let_the_run_begin.wait(10)
        return begin_run(self)

    monkeypatch.setattr(Timeline, "begin_run", held)
    await http.post("/api/player/seek", json={"position": 5})
    state = controller.state()
    assert (state.status, state.phase) == ("connecting", "Seeking...")

    let_the_run_begin.set()
    await until(lambda: controller.state().status == "playing", "playing again")
    assert controller.state().phase is None


async def test_closing_the_stream_when_idle_if_asked(web, fake):
    http, controller = web
    await http.post("/api/settings", json={"keep_open": False})
    await join(http, fake)
    await http.post("/api/queue", json={"file": "first.mp4"})
    await until(lambda: controller.state().live, "going live")
    await until(lambda: not controller.state().live, "the stream to close", timeout=30)


@pytest.mark.real_time
async def test_changing_resolution_keeps_the_stream_and_resumes(web, fake):
    http, controller = web
    controller.settings = Settings()
    await join(http, fake)
    await http.post("/api/queue", json={"file": "long.mp4"})
    await until(lambda: controller.state().status == "playing", "playing")
    old = controller._stages.stage
    assert (old.plan.width, old.plan.height, old.plan.fps) == (1920, 1080, 30)
    old_bitrate = old.plan.bitrate
    await http.post("/api/player/seek", json={"position": 3})
    await until(lambda: controller.state().position >= 2.9, "the seek")
    reply = await http.post("/api/settings", json={"resolution": "360p", "fps": 15})
    assert reply.json()["settings"]["resolution"] == "360p"
    await until(
        lambda: (
            controller._stages.stage is not None
            and controller._stages.stage.plan.height == 360
            and controller.state().status == "playing"
        ),
        "the item to carry on at the new quality",
        timeout=40,
    )
    new = controller._stages.stage
    assert new is old
    kinds = [k for k, _ in fake.stream_events if k in ("create", "delete")]
    assert kinds == ["create"]
    last = fake.video_announcements[-1]["streams"][0]
    assert last["max_resolution"] == {"type": "fixed", "width": 640, "height": 360}
    assert last["max_framerate"] == 15
    assert (new.plan.width, new.plan.height, new.plan.fps) == (640, 360, 15)
    assert new.plan.bitrate < old_bitrate
    assert controller.state().current.title == "long"
    assert controller.state().position >= 2.9
    slate = new.slate
    assert (slate.plan().width, slate.plan().height) == (640, 360)
    assert slate.codec is not None
    _, reader = slate.reader("video")
    first = next(iter(reader.iter_timed()))
    reader.close()
    assert first.payload


@pytest.mark.parametrize("mode", ["go_live", "camera", "audio"])
async def test_sound_is_sent_in_every_mode(web, fake, monkeypatch, mode):
    """Real audio (not the slate's silence) reaches the wire soon after an item
    is queued, whichever way the stream is opened."""
    import time

    from strawberry.core.playback import sinks

    http, controller = web
    first: list[float] = []
    original = sinks.AudioSink.send

    def spy(self, payload, pts=None, *args, **kwargs):
        if len(payload) > 10 and not first:
            first.append(time.monotonic())
        return original(self, payload, pts, *args, **kwargs)

    monkeypatch.setattr(sinks.AudioSink, "send", spy)
    await http.post("/api/settings", json={"mode": mode})
    await join(http, fake)
    queued = time.monotonic()
    await http.post("/api/queue", json={"file": "long.mp4"})
    await until(lambda: first, "audio to be sent", timeout=8)
    assert first[0] - queued < 4


@pytest.mark.real_time
async def test_auto_quality_is_raised_in_place_for_a_faster_item(web, fake, library):
    make_clip(library / "fast.mp4", seconds=6.0, fps=60)
    http, controller = web
    controller.settings = Settings()
    await join(http, fake)
    await http.post("/api/queue", json={"file": "first.mp4"})
    await until(lambda: controller.state().status == "playing", "the 30 fps item")
    stage = controller._stages.stage
    assert stage.plan.fps == 30
    await http.post("/api/queue", json={"file": "fast.mp4"})
    await until(
        lambda: (
            controller._stages.stage is not None
            and controller._stages.stage.plan.fps == 60
            and controller.state().current
            and controller.state().current.title == "fast"
            and controller.state().status == "playing"
        ),
        "the stream to be raised for the 60 fps item",
        timeout=40,
    )
    assert controller._stages.stage is stage
    assert [k for k, _ in fake.stream_events if k == "create"] == ["create"]
    await http.post("/api/settings", json={"fps": 30})
    assert controller._floor is None


async def test_the_next_item_is_already_decoding_before_its_turn(
    web, fake, monkeypatch
):
    import strawberry.app.player.prefetch as module

    opened: list[str] = []
    real = module.open_source

    def spy(target, **kwargs):
        opened.append(target.rsplit("/", 1)[-1])
        return real(target, **kwargs)

    monkeypatch.setattr(module, "open_source", spy)
    http, controller = web
    await join(http, fake)
    await http.post("/api/queue", json={"file": "long.mp4"})
    await http.post("/api/queue", json={"file": "first.mp4"})
    await until(
        lambda: controller._ahead.opening() is not None, "the next item to be opened"
    )
    task = controller._ahead.opening()
    assert task is not None
    source = await asyncio.wait_for(asyncio.shield(task), 20)
    await until(
        lambda: (source.buffered_until or 0) > 1.0, "its first seconds to be made"
    )
    assert controller.state().current.title == "long"
    await until(
        lambda: (
            controller.state().current
            and controller.state().current.title == "first"
            and controller.state().status == "playing"
        ),
        "the warmed item to play",
        timeout=40,
    )
    assert opened == ["long.mp4", "first.mp4"], "each item is opened once"


@pytest.mark.real_time
async def test_a_video_queued_before_joining_opens_the_stream_once_at_its_size(
    web, fake, library
):
    make_clip(library / "fast.mp4", seconds=6.0, fps=60)
    http, controller = web
    controller.settings = Settings()
    await http.post("/api/queue", json={"file": "fast.mp4"})
    await join(http, fake)
    await until(
        lambda: controller.state().status == "playing", "the queued video", timeout=40
    )
    assert controller._stages.stage.plan.fps == 60
    assert [k for k, _ in fake.stream_events if k == "create"] == ["create"]
    assert controller.state().phase is None


async def test_changing_codec_survives_a_slow_deletion_and_a_lost_request(
    web, fake, monkeypatch
):
    from strawberry.core.signaling import gateway as gateway_module

    monkeypatch.setattr(gateway_module, "STREAM_CREATE_WAIT_SECONDS", 1.0)
    http, controller = web
    await join(http, fake)
    await http.post("/api/queue", json={"file": "long.mp4"})
    await until(lambda: controller.state().position > 2.0, "two seconds in", timeout=30)
    fake.stream_delete_delay = 0.5
    fake.ignore_stream_creates = 1
    old = controller._stages.stage
    await http.post("/api/settings", json={"codec": "VP8"})
    await until(
        lambda: (
            controller._stages.stage is not None
            and controller._stages.stage is not old
            and controller.state().status == "playing"
        ),
        "the item to carry on after the change",
        timeout=40,
    )
    assert controller.state().error is None
    assert controller.state().position >= 1.5


async def test_a_stream_that_cannot_be_remade_says_so_instead_of_hanging(
    web, fake, monkeypatch
):
    from strawberry.core.signaling import gateway as gateway_module

    monkeypatch.setattr(gateway_module, "STREAM_CREATE_WAIT_SECONDS", 0.4)
    http, controller = web
    await join(http, fake)
    await http.post("/api/queue", json={"file": "long.mp4"})
    await until(lambda: controller.state().status == "playing", "playing")
    fake.ignore_stream_creates = 99
    await http.post("/api/settings", json={"codec": "VP8"})
    await until(
        lambda: controller.state().error is not None, "an error to be shown", timeout=30
    )
    assert "stream" in (controller.state().error or "").lower()
    assert controller.state().phase is None


async def test_waiting_on_the_source_is_reported_with_the_numbers(
    web, fake, monkeypatch
):
    import re

    from strawberry.app.player import controller as controller_module

    http, controller = web
    await join(http, fake)
    await http.post("/api/queue", json={"file": "long.mp4"})
    await until(lambda: controller.state().status == "playing", "playing")
    await until(lambda: controller.state().position > 1.0, "frames to flow")
    assert controller.state().buffering is None

    monkeypatch.setattr(controller_module, "starved", lambda *_: True)
    await until(lambda: controller.state().buffering is not None, "buffering")
    shown = controller.state().buffering
    assert re.fullmatch(
        r"[\d.]+(B|KiB|MiB)/[\d.]+(B|KiB|MiB) "
        r"\((for approx\. \d+ seconds?|stalled)\)",
        shown.text,
    ), shown.text
    assert shown.need > 0 and 0.0 <= shown.fraction <= 1.0
    assert shown.have > 0

    revs = controller.state().rev
    await until(lambda: controller.state().rev > revs, "the numbers to be pushed")

    monkeypatch.undo()
    await until(lambda: controller.state().buffering is None, "buffering to clear")
