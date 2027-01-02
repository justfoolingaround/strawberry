"""Audio only: the sound of a video, with its picture never made.

The audio mode used to build the whole picture pipeline and never read it. Once
the unread pictures filled their buffer, the one thread reading the file waited
for room that never came, and the sound stopped for good partway through.
"""

from __future__ import annotations

import asyncio
import contextlib
import threading
from typing import cast

import pytest
from strawberry_cord_testing.media import make_clip

from strawberry_remote.core.facade import VoiceSession
from strawberry_remote.core.media.codecs.specs import VIDEO_CODECS
from strawberry_remote.core.media.source import PlainSource
from strawberry_remote.core.media.source import pyav_source as pyav_module
from strawberry_remote.core.media.source.types import MediaSource
from strawberry_remote.core.playback import session as session_module
from strawberry_remote.core.playback.session import NothingToSend

from .support.webui import join, until

SMALL_READ_AHEAD = 0.3
"""Seconds read ahead, so that unread pictures would fill their buffer at once."""


@pytest.fixture
def small_buffers(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pyav_module, "READ_AHEAD_SECONDS", SMALL_READ_AHEAD)


def test_without_the_picture_the_whole_sound_is_read_and_no_picture_made(
    tmp_path, small_buffers
):
    clip = make_clip(tmp_path / "v.mp4", seconds=4.0)
    source = PlainSource(str(clip))
    _ = source.configure(VIDEO_CODECS["H264"], picture=False)
    current, reader = source.reader("audio")
    packets: list[object] = []
    done = threading.Event()

    def read() -> None:
        packets.extend(reader.iter_timed())
        done.set()

    threading.Thread(target=read, daemon=True).start()
    try:
        assert done.wait(20), f"the sound stopped after {len(packets)} packets"
        assert len(packets) >= 3.5 / 0.02
        assert current.video_encoder is None, "a picture was being made"
        assert current.buffer_bytes()[0] == 0, "what was read is all there was"
    finally:
        source.release(current)
        source.discard()


async def test_the_audio_mode_plays_a_video_to_its_end(web, fake, small_buffers):
    http, controller = web
    await http.post("/api/settings", json={"mode": "audio"})
    await join(http, fake)
    await http.post("/api/queue", json={"file": "long.mp4"})
    await until(lambda: controller.state().status == "playing", "playing")
    await until(
        lambda: controller.state().current is None, "the end of the item", timeout=30
    )
    assert controller.state().error is None


class _Silent:
    has_audio = False


class _Conn:
    def bind_clock(self, clock: object) -> None:
        pass


def test_a_playback_with_nothing_to_send_is_refused():
    """A video without sound in a voice channel started no track, and then
    waited for one to end."""
    with pytest.raises(NothingToSend):
        _ = session_module._start(
            cast("session_module.SendConnection", _Conn()),
            cast("MediaSource", _Silent()),
            video_fps=None,
            pause_event=None,
        )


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


def test_without_the_picture_a_separate_video_file_is_not_read(tmp_path):
    """Sound in a second file (as a site serves it): the file of pictures was read
    through anyway, fetching a whole video for nothing."""
    from strawberry_remote.core.media.source.pyav_source import PyAVSource

    pictures = make_clip(tmp_path / "v.mp4", seconds=3.0, audio=False)
    sound = make_clip(tmp_path / "a.mp4", seconds=3.0)
    source = PyAVSource(
        str(pictures), audio_source=str(sound), buffered=True, picture=False
    )
    try:
        packets = list(source.audio.iter_timed())
        assert len(packets) >= 2.5 / 0.02
        assert source._video_buf.bytes_ahead == 0, "the pictures were read"
    finally:
        source.close()


def _sound_packets(path) -> int:
    source = PlainSource(str(path))
    _ = source.configure(VIDEO_CODECS["H264"], picture=False)
    held, reader = source.reader("audio")
    count = sum(1 for _ in reader.iter_timed())
    source.release(held)
    source.discard()
    return count


def test_the_sound_is_sent_to_its_last_sample_whatever_its_rate(tmp_path):
    """The bug this catches: at the end the resampler's last samples were thrown
    away (and the decoder's never asked for), so a 44.1 kHz file lost its tail."""
    usual = make_clip(tmp_path / "48k.mp4", seconds=1.0, width=160, height=120)
    other = make_clip(
        tmp_path / "44k.mp4", seconds=1.0, width=160, height=120, sample_rate=44_100
    )
    assert _sound_packets(other) == _sound_packets(usual)


async def test_a_skip_while_the_sound_opens_never_shows_it_playing(
    web, fake, small_buffers, monkeypatch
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


def _fill_sound(source: object) -> None:
    """Fill the sound's buffer to the brim, the picture's left empty."""
    buffer = cast("pyav_module.PyAVSource", source)._audio_buf
    at = 0.0
    while buffer._has_room():
        buffer.put(at, b"\xf8\xff\xfe")
        at += 0.02


@pytest.mark.parametrize("separate", [True, False])
def test_a_full_sound_buffer_holds_up_the_picture_only_from_the_same_file(
    tmp_path, separate: bool
):
    """On a Pi the sound of a YouTube video (a file of its own) filled its buffer
    while the picture was still coming: the player took that for "nothing more
    will come", ended the buffering screen, starved again and looped."""
    pictures = make_clip(tmp_path / "v.mp4", seconds=3.0, audio=not separate)
    sound = make_clip(tmp_path / "a.mp4", seconds=3.0)
    source = pyav_module.PyAVSource(
        str(pictures), audio_source=str(sound) if separate else None, buffered=True
    )
    try:
        _fill_sound(source)
        assert source._video_buf.bytes_ahead == 0
        assert source.buffer_complete() is not separate
    finally:
        source.close()
