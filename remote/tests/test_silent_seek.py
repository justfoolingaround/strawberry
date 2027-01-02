"""A video with no sound, sought far in, shows its picture at once."""

from __future__ import annotations

import asyncio

import pytest
from strawberry_cord_testing.media import make_clip

from .support.webui import join, until

pytestmark = pytest.mark.usefixtures("fast_time")


async def test_a_silent_video_sought_far_in_shows_its_picture_at_once(
    web, fake, library
):
    """The bug this catches: the silence standing in for its sound counted from
    zero on every run, and the run starts at the earlier of the two; so after a
    seek to 60 s the picture waited a minute while silence played."""
    make_clip(
        library / "silent.mp4", seconds=80.0, width=160, height=120, fps=15, audio=False
    )
    http, controller = web
    await join(http, fake)
    await http.post("/api/queue", json={"file": "silent.mp4"})
    await until(lambda: controller.state().status == "playing", "playing")
    session = fake.voice_sessions[-1]
    await until(lambda: len(session.video_frames()) > 5, "pictures")
    await http.post("/api/player/seek", json={"position": 60.0})
    await asyncio.sleep(0.5)
    before = len(session.video_frames())
    await asyncio.sleep(2.0)
    assert len(session.video_frames()) > before + 10, "the picture goes on at once"
    assert controller.state().position >= 59.0
