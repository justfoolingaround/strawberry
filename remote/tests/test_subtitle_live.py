"""A stream's own subtitles: read while it plays, and shown from what has arrived."""

import av
import numpy as np
from av.stream import Disposition

import strawberry_remote.core.media.source.pyav_source as pyav
from strawberry_remote.core.media.subtitles import Cue, LiveCues
from strawberry_remote.subtitles import SubtitleSession

from .support.serving import serving
from .support.subtitled import make_subtitled

NONE = Disposition(0)
TRACKS = [("eng", "", NONE), ("rus", "", NONE)]


def cue(start, end, text):
    return Cue(start, end, text)


def test_a_cue_read_twice_is_kept_once():
    cues = LiveCues()
    cues.add([cue(1, 2, "a")])
    cues.add([cue(1, 2, "a"), cue(3, 4, "b")])
    assert len(cues) == 2
    assert [c.text for c in cues.active_at(1.5)] == ["a"]


def test_cues_added_after_a_look_are_found_by_the_next_look():
    cues = LiveCues()
    assert cues.active_at(1.5) == []
    cues.add([cue(1, 2, "late")])
    assert [c.text for c in cues.active_at(1.5)] == ["late"]


def test_the_tracks_of_a_stream_are_listed_without_reading_the_file(tmp_path):
    body = make_subtitled(tmp_path / "s.mkv", TRACKS).read_bytes()
    with serving(body) as url:
        probe, container = pyav.PyAVSource.probe_open(url)
        container.close()
    assert [(t.id, t.language) for t in probe.subtitles] == [
        ("embedded-1", "en"),
        ("embedded-2", "ru"),
    ]


def play_through(url, sinks):
    source = pyav.PyAVSource(
        url, codec="H264", width=64, height=48, framerate=10, subtitle_sinks=sinks
    )
    with source:
        for _ in source.stream_video():
            pass


def test_cues_are_collected_by_the_stream_they_belong_to(tmp_path):
    body = make_subtitled(tmp_path / "s.mkv", TRACKS).read_bytes()
    with serving(body) as url:
        probe, container = pyav.PyAVSource.probe_open(url)
        container.close()
        sinks = {
            int(t.location.removeprefix("stream:")): LiveCues() for t in probe.subtitles
        }
        play_through(url, sinks)
    first, second = (sinks[i] for i in sorted(sinks))
    assert [c.text for c in first.active_at(1.0)] == ["Hello 1 there"]
    assert [c.text for c in second.active_at(1.0)] == ["Hello 2 there"]


def test_a_stream_nobody_collects_for_is_passed_over_and_the_others_still_fill(
    tmp_path,
):
    path = make_subtitled(tmp_path / "s.mkv", TRACKS)
    only_second = {2: LiveCues()}
    play_through(str(path), only_second)
    assert len(only_second[2]) > 0


def frame():
    return av.VideoFrame.from_ndarray(
        np.zeros((240, 320, 3), dtype=np.uint8), format="rgb24"
    )


def drawn(session, seconds):
    shown = session.burner(frame(), seconds)
    return bool(shown.to_ndarray(format="rgb24").any())


async def test_the_session_picks_a_streamed_track_by_language_and_shows_what_has_arrived(
    tmp_path,
):
    path = make_subtitled(tmp_path / "s.mkv", TRACKS)
    probe, container = pyav.PyAVSource.probe_open(str(path))
    container.close()
    sinks = {
        int(t.location.removeprefix("stream:")): LiveCues() for t in probe.subtitles
    }
    session = SubtitleSession(mode="auto", languages=["en"], changed=lambda: None)
    await session.open(media=None, offered=[], inside=probe.subtitles, live=sinks)
    assert session.selected is not None and session.selected.language == "en"
    assert not drawn(session, 1.0), "nothing has been read yet"
    play_through(str(path), sinks)
    assert drawn(session, 1.0), "the cues that came in since are shown"
    session.choose("embedded-2")
    assert session.selected is not None and session.selected.language == "ru"
    assert drawn(session, 1.0)
    session.choose("off")
    assert not drawn(session, 1.0)


async def test_a_streamed_track_whose_cues_are_not_being_read_is_not_offered(
    tmp_path,
):
    path = make_subtitled(tmp_path / "s.mkv", TRACKS)
    probe, container = pyav.PyAVSource.probe_open(str(path))
    container.close()
    session = SubtitleSession(mode="auto", languages=["en"], changed=lambda: None)
    await session.open(media=None, offered=[], inside=probe.subtitles, live={})
    assert session.selected is None and session.tracks == ()
