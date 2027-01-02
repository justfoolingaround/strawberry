"""Seeking: start the source part-way in, and move a running playback.

The run-up to a seek (decoded from the keyframe before the target) must not be
played, audio and video must resume together, and the RTP clock must carry on
unbroken so the viewer sees a cut in one stream, not a new stream.
"""

from __future__ import annotations

import asyncio
import itertools
import time

import pytest
from strawberry_cord_testing.media import make_clip, remux_to_mkv

from strawberry_remote.core.media.source import PlainSource
from strawberry_remote.core.media.source.pyav_source import PyAVSource

from .support.client import go_live
from .support.media_session import until
from .test_source_probe import serving

pytestmark = pytest.mark.usefixtures("fast_time")

FAR_SECONDS = 40.0


@pytest.fixture(scope="module")
def long_clip(tmp_path_factory):
    return make_clip(tmp_path_factory.mktemp("seek") / "long.mp4", seconds=8.0)


@pytest.fixture(scope="module")
def far_clip(tmp_path_factory):
    """Longer than the read-ahead, so a far target is not already held."""
    return make_clip(
        tmp_path_factory.mktemp("far") / "far.mp4",
        seconds=FAR_SECONDS,
        width=160,
        height=120,
    )


def _open(clip, **options) -> PyAVSource:
    return PyAVSource(
        str(clip), codec="H264", width=320, height=240, framerate=30, **options
    )


def _first(items):
    for item in items:
        return item
    raise AssertionError("no items")


@pytest.mark.parametrize(
    ("start", "earliest", "latest"),
    [(4.0, 3.99, 4.2), (None, 0.0, 0.1)],
    ids=["told-where", "from-the-beginning"],
)
def test_a_source_starts_where_it_is_told(long_clip, start, earliest, latest):
    options = {} if start is None else {"start_seconds": start}
    with _open(long_clip, **options) as source:
        video = _first(source.stream_video_timed())
        audio = _first(source.stream_audio_timed())
    assert video.pts is not None and earliest <= video.pts < latest, video.pts
    # the audio codec's priming sample can start a hair before the target
    assert audio.pts is not None and earliest - 0.03 <= audio.pts < latest, audio.pts


def test_a_seek_in_a_remux_begins_on_the_key_frame_at_or_before_it(long_clip):
    """A remux cannot begin between key frames: it starts on the one before."""
    with _open(long_clip, bitrate=50_000_000, start_seconds=2.5) as source:
        assert not source.reencoded
        assert source.start_seconds <= 2.5
        first = _first(source.stream_video_timed())
    assert first.pts == pytest.approx(source.start_seconds)
    assert 5 in {nal[0] & 0x1F for nal in first.payload}, "a key frame"


def test_duration_and_seekability(long_clip):
    source = PlainSource(str(long_clip))
    assert source.duration is not None and 7.5 < source.duration < 8.5
    assert source.seekable
    assert source.seek(100.0) <= source.duration
    assert source.seek(-5.0) == 0.0


def test_a_long_hold_by_the_reader_loses_nothing(long_clip):
    """The sender can be held for seconds (the start gate, a pause, a seek);
    the decoder must wait for it rather than discard what it made, or both
    streams resume ahead, by different amounts."""
    with _open(long_clip, buffered=True) as source:
        audio, video = source.stream_audio_timed(), source.stream_video_timed()
        a0, v0 = _first(audio), _first(video)
        time.sleep(0.5)
        a1, v1 = next(audio), next(video)
    assert a1.pts - a0.pts == pytest.approx(0.02, abs=0.001)
    assert v1.pts - v0.pts == pytest.approx(1 / 30, abs=0.002)


async def test_seeking_a_running_playback_cuts_the_stream(fake, long_clip):
    holder: list = []
    async with go_live(fake, long_clip, playbacks=holder) as (_, _, session):
        playback = holder[0]
        await fake.wait_for(lambda: len(session.video_frames()) >= 20, what="frames")
        assert playback.seekable
        assert 0.0 <= playback.position < 2.5
        await until(lambda: (playback.buffered_until or 0) >= 6.0, "5 s buffered")
        before = session.video_frames()[-1].rtp_timestamp
        landed = playback.seek(5.0)
        assert landed == pytest.approx(5.0, abs=0.01)
        assert playback.position >= 4.9
        count = len(session.video_frames())
        await fake.wait_for(
            lambda: len(session.video_frames()) >= count + 25, what="frames after seek"
        )
        assert 4.9 <= playback.position < 7.0, playback.position
        stamps = [f.rtp_timestamp for f in session.video_frames()]
        assert all(b >= a for a, b in itertools.pairwise(stamps)), "RTP clock went back"
        assert stamps[-1] > before


async def test_skip_moves_relative_to_the_present(fake, long_clip):
    holder: list = []
    async with go_live(fake, long_clip, playbacks=holder) as (_, _, session):
        playback = holder[0]
        await fake.wait_for(lambda: len(session.video_frames()) >= 10, what="frames")
        await until(lambda: (playback.buffered_until or 0) >= 6.0, "5 s buffered")
        here = playback.position
        playback.skip(3.0)
        # the clip has a key frame every second, and a seek lands on the nearest
        assert playback.position == pytest.approx(round(here + 3.0), abs=0.01)


async def test_seeking_while_paused_applies_on_resume(fake, long_clip):
    holder: list = []
    async with go_live(fake, long_clip, playbacks=holder) as (_, _, session):
        playback = holder[0]
        await fake.wait_for(lambda: len(session.video_frames()) >= 10, what="frames")
        playback.pause()
        await asyncio.sleep(0.1)
        playback.seek(6.0)
        await asyncio.sleep(0.2)
        assert playback.position == pytest.approx(6.0, abs=0.05), "paused clock moved"
        count = len(session.video_frames())
        playback.resume()
        await fake.wait_for(
            lambda: len(session.video_frames()) >= count + 10,
            what="frames after resume",
        )
        assert playback.position >= 6.0


async def test_a_source_that_cannot_seek_says_so(fake, long_clip, monkeypatch):
    holder: list = []
    monkeypatch.setattr(PlainSource, "duration", property(lambda self: None))
    async with go_live(fake, long_clip, playbacks=holder):
        playback = holder[0]
        assert not playback.seekable
        with pytest.raises(ValueError, match="cannot seek"):
            playback.seek(3.0)


async def test_a_playback_that_does_not_repeat_reports_its_end(fake, clip):
    """The queue advances on this: the source ended, nothing restarted it."""
    holder: list = []
    async with go_live(fake, clip, playbacks=holder, repeat=False) as (_, _, session):
        playback = holder[0]
        done = asyncio.Event()
        loop = asyncio.get_running_loop()
        playback.when_finished(lambda: loop.call_soon_threadsafe(done.set))
        await asyncio.wait_for(done.wait(), timeout=15)
        assert playback.finished
        await asyncio.sleep(0.1)
        frames = len(session.video_frames())
        await asyncio.sleep(0.4)
        assert len(session.video_frames()) == frames


async def test_a_looping_playback_never_finishes(fake, clip):
    holder: list = []
    async with go_live(fake, clip, playbacks=holder, repeat=True) as (_, _, session):
        playback = holder[0]
        await fake.wait_for(lambda: len(session.video_frames()) >= 20, what="frames")
        assert not playback.finished


async def test_a_seek_inside_the_buffer_moves_without_reopening(fake, long_clip):
    playbacks: list = []
    async with go_live(fake, long_clip, playbacks=playbacks, repeat=False):
        playback = playbacks[0]
        await until(lambda: playback.started and playback.position > 1.5, "playing")
        source = playback.source
        first_pipeline = source._current
        await until(lambda: (source.buffered_until or 0) >= 7.5, "the clip buffered")
        landed = playback.seek(6.0)
        assert 5.0 <= landed <= 6.5
        await until(
            lambda: playback.started and playback.position > landed + 0.5, "past 6s"
        )
        assert source._current is first_pipeline
        assert source._current is not None and not source._current._closed
        back = playback.seek(1.0)
        assert 0.0 <= back <= 1.6
        await until(
            lambda: playback.started and playback.position > back + 0.5, "past 1s"
        )
        assert source._current is first_pipeline


async def test_a_seek_beyond_the_buffer_still_reopens(fake, far_clip):
    """A source longer than the read-ahead: far targets are not held."""
    playbacks: list = []
    async with go_live(fake, far_clip, playbacks=playbacks, repeat=False):
        playback = playbacks[0]
        await until(lambda: playback.started, "playing")
        first_pipeline = playback.source._current
        landed = playback.seek(35.0)
        assert landed == pytest.approx(35.0, abs=0.5)
        await until(lambda: playback.started and playback.position > 35.5, "past 35s")
        assert playback.source._current is not first_pipeline


async def test_a_matroska_stream_is_seekable_and_keeps_its_audio(fake, tmp_path):
    """What a torrent's matroska file is: a length only in the header, served
    from the start. It used to be taken for a live source: no seeking, and
    audio thrown away because a live source holds a second of it."""
    mkv = remux_to_mkv(make_clip(tmp_path / "a.mp4", seconds=8.0), tmp_path / "a.mkv")
    holder: list = []
    with serving(mkv.read_bytes()) as url:
        async with go_live(fake, url, playbacks=holder) as (_, _, session):
            playback = holder[0]
            await fake.wait_for(
                lambda: len(session.video_frames()) >= 20, what="frames"
            )
            assert playback.seekable
            assert playback.duration == pytest.approx(8.0, abs=0.3)
            await fake.wait_for(
                lambda: len(session.audio_frames()) >= 60,
                what="audio at the right pace",
            )
            assert playback.stats().dropped_audio == 0
