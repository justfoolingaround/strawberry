"""Subtitle streams inside a media file: which are offered and what they say."""

import av
import pytest
from av.stream import Disposition

from strawberry_remote.core.media.subtitles import (
    constants,
    embedded_tracks,
    read_embedded,
)

from .support.subtitled import make_subtitled

NONE = Disposition(0)


@pytest.fixture
def film(tmp_path):
    return make_subtitled(
        tmp_path / "film.mkv",
        [
            ("eng", "", Disposition.default),
            ("rus", "Dub titles", NONE),
            ("eng", "", Disposition.forced),
        ],
    )


def test_every_text_stream_is_a_track_with_what_the_file_says_about_it(film):
    with av.open(str(film)) as container:
        tracks = embedded_tracks(container)
    assert [(t.language, t.default, t.forced, t.source, t.format) for t in tracks] == [
        ("en", True, False, "embedded", "srt"),
        ("ru", False, False, "embedded", "srt"),
        ("en", False, True, "embedded", "srt"),
    ]
    assert len({t.id for t in tracks}) == 3
    assert [t.location for t in tracks] == [f"stream:{n}" for n in (1, 2, 3)]
    assert tracks[1].label == "Russian - Dub titles"
    assert "forced" in tracks[2].label.lower()


def test_a_stream_is_read_by_its_location_into_ordered_cues(film):
    cues = read_embedded(str(film), "stream:2")
    assert [(c.start, c.end, c.text) for c in cues] == [
        (0.5, 1.5, "Hello 2 there"),
        (1.6, 1.9, "Second"),
    ]
    assert read_embedded(str(film), "stream:3")[0].text == "Hello 3 there"


def test_a_file_without_subtitles_has_no_tracks(tmp_path):
    plain = make_subtitled(tmp_path / "plain.mkv", [])
    with av.open(str(plain)) as container:
        assert embedded_tracks(container) == []


def test_only_streams_of_a_text_codec_are_offered(film, monkeypatch):
    monkeypatch.setattr(constants, "TEXT_CODECS", frozenset({"ass"}))
    with av.open(str(film)) as container:
        assert embedded_tracks(container) == []
