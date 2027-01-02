"""What to play, as Straw Player track requests."""

from pathlib import Path

import pytest
from pydantic import ValidationError
from strawberry_link.tracks import (
    Media,
    SlateImages,
    Still,
    describe,
    locate,
    media,
    media_request,
    title_of,
)

from .support.link_sources import Painted, looked

PNG = b"\x89PNG\r\n\x1a\n"


def test_an_address_is_kept_and_a_path_made_absolute(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert locate("https://media.test/a.m3u8") == "https://media.test/a.m3u8"
    assert locate("HTTP://media.test/a") == "HTTP://media.test/a"
    assert locate("clip.mp4") == str(tmp_path / "clip.mp4")
    assert locate("file:///srv/clip.mp4") == "/srv/clip.mp4"


def test_a_title_is_the_file_name_and_never_the_query():
    assert title_of("/srv/films/A Film.mkv") == "A Film.mkv"
    assert title_of("https://media.test/v/clip%20one.mp4?sig=abc") == "clip one.mp4"
    assert title_of("https://media.test/") == "media.test"
    assert title_of("https://user:password@media.test/") == "media.test"
    assert title_of("/srv/100%25.mkv") == "100%25.mkv"
    assert media("https://media.test/a.mp4?k=1").title == "a.mp4"
    assert media("/srv/a.mp4", title="Named").title == "Named"


def test_media_keeps_its_addresses_out_of_its_repr():
    item = Media(
        url="https://media.test/v.mp4?sig=1",
        audio_url="https://media.test/a.m4a?sig=2",
        headers=(("Cookie", "c"),),
    )
    assert "sig" not in repr(item) and "Cookie" not in repr(item)
    with pytest.raises(ValidationError):
        item.start = 3.0  # frozen


def test_a_looked_up_item_becomes_a_media_track_with_its_separate_audio():
    request = media_request(
        looked("https://media.test/v.mp4", "https://media.test/a.m4a"),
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


def test_an_item_starts_where_it_asks_unless_told_otherwise():
    item = looked("/srv/a.mp4", start=30.0)
    assert media_request(item).start == 30.0
    assert media_request(item, start=4.0).start == 4.0


def test_headers_go_with_their_own_address():
    item = Media(
        url="https://media.test/v.mp4",
        audio_url="https://media.test/a.m4a",
        headers=(("Referer", "https://media.test/"),),
        audio_headers=(("Referer", "https://audio.test/"),),
    )
    request = media_request(item)
    assert request.headers == (("Referer", "https://media.test/"),)
    assert request.audio_headers == (("Referer", "https://audio.test/"),)


def test_audio_that_is_the_picture_is_not_sent_twice():
    item = looked("https://media.test/v.mp4", "https://media.test/v.mp4")
    assert media_request(item).audio_url is None


def test_a_live_stream_starts_at_the_edge_and_never_loops():
    request = media_request(
        looked("https://live.test/index.m3u8", duration=None), start=30.0, loop=True
    )
    assert request.live
    assert request.latency == "edge"
    assert request.start == 0.0
    assert not request.loop


def test_a_silent_item_asks_for_no_audio_and_ids_are_fresh():
    first = media_request(looked("/srv/a.mp4", sound=False))
    second = media_request(looked("/srv/a.mp4", sound=False))
    assert not first.audio
    assert first.id != second.id


def test_what_plays_is_described_without_its_address():
    assert describe(looked("https://media.test/secret.mp4")) == "a media item"
    assert (
        describe(looked("https://live.test/i.m3u8", duration=None)) == "a live stream"
    )
    assert describe(Still(png=PNG)) == "a picture"


def test_slate_images_are_reused_until_they_change_and_released_when_let_go():
    images = SlateImages()
    shown = Painted(title="Idle")
    folder = images.folder
    try:
        first, fresh = images.request(shown.title, shown.render())
        assert fresh
        assert first.kind == "image" and first.loop and not first.audio
        assert first.title == "Idle"
        assert Path(first.url).read_bytes().startswith(PNG)
        again, fresh = images.request(shown.title, shown.render())
        assert not fresh
        assert again.resource_id == first.resource_id
        shown.colour = (0, 0, 255)
        changed, fresh = images.request(shown.title, shown.render())
        assert fresh and changed.resource_id != first.resource_id
        images.release(changed.resource_id or "")
        assert Path(changed.url).exists()  # the newest stays: it may be shown again
        images.release(first.resource_id or "")
        assert not Path(first.url).exists()
    finally:
        images.close()
    assert not folder.exists()
