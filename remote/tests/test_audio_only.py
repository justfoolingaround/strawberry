"""Voice only: the sound of a video is sent, and its picture is no part of it."""

from __future__ import annotations

import asyncio
import contextlib

from strawberry_cord import VoiceSession
from strawberry_cord_testing.media import make_clip

from .support.webui import join, until


async def test_the_audio_mode_plays_a_video_to_its_end(web, fake):
    http, controller = web
    await http.post("/api/settings", json={"mode": "audio"})
    await join(http, fake)
    await http.post("/api/queue", json={"file": "long.mp4"})
    await until(lambda: controller.state().status == "playing", "playing")
    await until(
        lambda: controller.state().current is None, "the end of the item", timeout=30
    )
    assert controller.state().error is None
    session = fake.voice_sessions[-1]
    assert len(session.audio_frames()) >= 7.5 / 0.02, "all eight seconds were sent"
    assert not session.video_frames()


async def test_a_video_without_sound_in_the_audio_mode_fails_and_the_queue_goes_on(
    web, fake, library, logs
):
    http, controller = web
    _ = make_clip(library / "mute.mp4", seconds=2.0, audio=False)
    await http.post("/api/settings", json={"mode": "audio"})
    await join(http, fake)
    await http.post("/api/queue", json={"file": "mute.mp4"})
    await http.post("/api/queue", json={"file": "first.mp4"})
    await until(
        lambda: (
            controller.state().current is not None
            and controller.state().current.title == "first"
        ),
        "the next item",
        timeout=30,
    )
    failed = [e.message for e in logs.records if "playback failed" in e.message]
    assert any("mute" in m and "no sound" in m for m in failed), failed


async def test_a_skip_while_the_sound_opens_never_shows_it_playing(
    web, fake, monkeypatch
):
    """The bug this catches: a skip while the sound opened only settled the
    item's end, so it was shown playing, and its senders ran, before it ended."""
    http, controller = web
    await http.post("/api/settings", json={"mode": "audio"})
    await join(http, fake)
    opened = VoiceSession.open_audio
    shown: list[tuple[str, str | None]] = []
    skipped = asyncio.Event()

    @contextlib.asynccontextmanager
    async def skipped_meanwhile(self, source, **options):
        async with opened(self, source, **options) as playback:
            controller._interrupt_current("skip")
            skipped.set()
            yield playback

    publish = controller._publish

    def noted() -> None:
        current = controller._current
        shown.append((controller._status, current.title if current else None))
        publish()

    monkeypatch.setattr(VoiceSession, "open_audio", skipped_meanwhile)
    monkeypatch.setattr(controller, "_publish", noted)
    await http.post("/api/queue", json={"file": "first.mp4"})
    _ = await asyncio.wait_for(skipped.wait(), 20)
    await until(lambda: controller._runner is None, "the item to end")
    assert ("playing", "first") not in shown


async def test_a_lost_voice_connection_is_reopened_where_the_item_was(web, fake):
    """The bug this catches: only Go Live and the camera were watched for a lost
    connection; voice only went on "playing" into nothing."""
    http, controller = web
    await http.post("/api/settings", json={"mode": "audio"})
    await join(http, fake)
    await http.post("/api/queue", json={"file": "long.mp4"})
    await until(lambda: controller.state().position >= 1.5, "a moment in")
    playback = controller._playback
    playback.lost.set()
    await until(
        lambda: controller._playback not in (None, playback), "the sound reopened"
    )
    await until(lambda: controller.state().status == "playing", "playing again")
    assert controller.state().current.title == "long"
    assert controller.state().position >= 1.0, "picked up where it was"
