"""A slate on a persistent playback: drawn, encoded, then handed over."""

import io
import itertools
import threading
import time

import pytest
from PIL import Image

from strawberry_remote.core.media.codecs.specs import VIDEO_CODECS
from strawberry_remote.core.media.source import slate as slate_module
from strawberry_remote.core.media.source.slate import SlateSource, blank
from strawberry_remote.core.media.source.source import VideoPlan
from strawberry_remote.core.playback.preview import Preview


def _plan() -> VideoPlan:
    return VideoPlan(
        width=320, height=240, fps=10, bitrate=500_000, bitrate_max=700_000
    )


@pytest.mark.parametrize("name", ["H264", "VP8"])
def test_a_slate_yields_encoded_frames_in_time(name: str) -> None:
    slate = SlateSource(lambda t, w, h: blank(w, h, (10, 20, 120)), _plan())
    _ = slate.configure(VIDEO_CODECS[name])
    current, reader = slate.reader("video")
    seen: list[float | None] = []
    for item in reader.iter_timed():
        seen.append(item.pts)
        assert item.payload
        if len(seen) == 25:
            break
    slate.release(current)
    assert seen[0] == 0.0
    assert seen[:5] == pytest.approx([i / 10 for i in range(5)])


def test_the_picture_is_asked_for_per_frame_with_elapsed_time() -> None:
    times: list[float] = []

    def draw(t: float, w: int, h: int):
        times.append(t)
        return blank(w, h)

    slate = SlateSource(draw, _plan()).configure(VIDEO_CODECS["H264"])
    current, reader = slate.reader("video")
    for n, _ in enumerate(reader.iter_timed()):
        if n == 10:
            break
    slate.release(current)
    assert times[:3] == pytest.approx([0.0, 0.1, 0.2])


def test_a_slate_cannot_seek_and_has_no_audio() -> None:
    slate = SlateSource(lambda t, w, h: blank(w, h), _plan())
    assert slate.has_audio is False and slate.seekable is False
    with pytest.raises(ValueError):
        _ = slate.seek(1)
    with pytest.raises(ValueError):
        _ = slate.reader("audio")


@pytest.mark.parametrize("name", ["H264", "VP8"])
def test_the_preview_shows_what_was_sent(name: str) -> None:
    """Decode the slate's own output back into a picture a browser can show."""
    slate = SlateSource(lambda t, w, h: blank(w, h, (200, 30, 30)), _plan())
    _ = slate.configure(VIDEO_CODECS[name])
    preview = Preview(VIDEO_CODECS[name], width=160, fps=50)
    got: list[bytes] = []
    seen = threading.Event()

    def listener(jpeg: bytes) -> None:
        got.append(jpeg)
        seen.set()

    stop = preview.listen(listener)
    current, reader = slate.reader("video")
    for n, item in enumerate(reader.iter_timed()):
        preview.offer(item)
        if seen.is_set() or n > 60:
            break
        time.sleep(0.01)
    seen.wait(5)
    slate.release(current)
    stop()
    preview.close()
    assert got and got[0][:2] == b"\xff\xd8"
    image = Image.open(io.BytesIO(got[0]))
    assert image.size == (160, 120)
    r, g, b = image.convert("RGB").getpixel((80, 60))
    assert r > 150 and g < 90 and b < 90, (r, g, b)


@pytest.mark.parametrize(("cost", "every"), [(0.0, 1), (0.02, 2), (0.2, 12)])
def test_a_slow_picture_is_repeated_not_fallen_behind(
    monkeypatch: pytest.MonkeyPatch, cost: float, every: int
) -> None:
    """A Pi took 31 ms to draw a 720p slate: at 60 fps it fell half a second behind
    and dropped it, over and over. Each frame still goes out, on time."""
    clock = [0.0]
    times: list[float] = []

    def draw(t: float, w: int, h: int):
        times.append(t)
        clock[0] += cost
        return blank(w, h)

    monkeypatch.setattr(slate_module.time, "perf_counter", lambda: clock[0])
    plan = VideoPlan(
        width=320, height=240, fps=30, bitrate=500_000, bitrate_max=700_000
    )
    slate = SlateSource(draw, plan)
    _ = slate.configure(VIDEO_CODECS["H264"])
    current, reader = slate.reader("video")
    seen: list[float | None] = []
    for item in reader.iter_timed():
        seen.append(item.pts)
        if len(seen) == 30:
            break
    slate.release(current)
    assert seen == pytest.approx([i / 30 for i in range(30)])
    gaps = [round((b - a) * 30) for a, b in itertools.pairwise(times)]
    assert gaps and set(gaps) == {every}, f"redrawn every {gaps} frames"
