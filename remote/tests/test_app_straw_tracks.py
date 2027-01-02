"""The app's sources as Straw Player track requests."""

import io
from pathlib import Path
from typing import cast

import pytest
from PIL import Image

from strawberry_remote.core.media.source.slate import SlateSource
from strawberry_remote.core.media.source.types import MediaSource
from strawberry_remote.straw.tracks import (
    NotRemotelyPlayable,
    SlateImages,
    locate,
    media_request,
    playable,
    render_slate,
)

from .support.app_link_sources import PLAN, Looked, slate

PNG = b"\x89PNG\r\n\x1a\n"


def test_an_address_is_kept_and_a_path_made_absolute(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert locate("https://media.test/a.m3u8") == "https://media.test/a.m3u8"
    assert locate("HTTP://media.test/a") == "HTTP://media.test/a"
    assert locate("clip.mp4") == str(tmp_path / "clip.mp4")
    assert locate("file:///srv/clip.mp4") == "/srv/clip.mp4"


def test_a_looked_up_item_becomes_a_media_track_with_its_separate_audio():
    request = media_request(
        Looked("https://media.test/v.mp4", "https://media.test/a.m4a"),
        start=12.5,
        loop=False,
    )
    assert request.kind == "media"
    assert request.url == "https://media.test/v.mp4"
    assert request.audio_url == "https://media.test/a.m4a"
    assert request.headers == () and request.audio_headers == ()
    assert request.start == 12.5
    assert not request.live and request.latency == "relaxed"
    assert request.title == "An item"
    assert request.audio


def test_audio_that_is_the_picture_is_not_sent_twice():
    assert (
        media_request(
            Looked("https://media.test/v.mp4", "https://media.test/v.mp4")
        ).audio_url
        is None
    )


def test_a_live_stream_starts_at_the_edge_and_never_loops():
    request = media_request(
        Looked("https://live.test/index.m3u8", duration=None), start=30.0, loop=True
    )
    assert request.live
    assert request.latency == "edge"
    assert request.start == 0.0
    assert not request.loop


def test_a_silent_item_asks_for_no_audio_and_ids_are_fresh():
    first = media_request(Looked("/srv/a.mp4", sound=False))
    second = media_request(Looked("/srv/a.mp4", sound=False))
    assert not first.audio
    assert first.id != second.id


def test_only_located_sources_and_slates_can_be_played():
    item = Looked("/srv/a.mp4")
    assert playable(item) is item

    class Other:
        pass

    with pytest.raises(NotRemotelyPlayable):
        playable(cast("MediaSource", Other()))


def test_a_slate_renders_to_a_png_of_its_plan():
    picture = render_slate(slate((255, 0, 0))[0])
    assert picture.startswith(PNG)
    image = Image.open(io.BytesIO(picture))
    assert image.size == (PLAN.width, PLAN.height)


def test_slate_images_are_reused_until_they_change_and_released_when_let_go():
    images = SlateImages()
    shown, paint = slate(title="Idle")
    folder = images.folder
    try:
        first, fresh = images.request(shown, render_slate(shown))
        assert fresh
        assert first.kind == "image" and first.loop and not first.audio
        assert first.title == "Idle"
        assert Path(first.url).read_bytes().startswith(PNG)
        again, fresh = images.request(shown, render_slate(shown))
        assert not fresh
        assert again.resource_id == first.resource_id
        paint[0] = (0, 0, 255)
        changed, fresh = images.request(shown, render_slate(shown))
        assert fresh and changed.resource_id != first.resource_id
        images.release(changed.resource_id or "")
        assert Path(changed.url).exists()  # the newest stays: it may be shown again
        images.release(first.resource_id or "")
        assert not Path(first.url).exists()
    finally:
        images.close()
    assert not folder.exists()
    assert isinstance(shown, SlateSource)
