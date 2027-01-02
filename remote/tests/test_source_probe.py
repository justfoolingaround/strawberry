"""The source package: prove it opens before any of the Discord work starts.

yt-dlp hands out URLs that 403 or have already expired, and that only shows
when something opens them. Doing it after joining voice and binding a socket
means every failure leaves a half-built session behind.
"""

from __future__ import annotations

import threading

import pytest
from strawberry_cord_testing.media import make_clip, remux_to_mkv

import strawberry_remote.core.media.source.pyav_source as pyav
from strawberry_remote.core.media.codecs.specs import VIDEO_CODECS
from strawberry_remote.core.media.source import (
    Located,
    NoSuchStream,
    PlainSource,
    ResolvedSource,
    SourceUnavailable,
)
from strawberry_remote.core.media.source.probe import probe_container_duration

from .support.serving import serving

BAD = "/nonexistent/definitely-not-a-file.mp4"


@pytest.fixture(scope="module")
def good(tmp_path_factory) -> str:
    return str(
        make_clip(
            tmp_path_factory.mktemp("probe") / "good.mp4",
            seconds=2.0,
            width=640,
            height=360,
        )
    )


@pytest.fixture
def resolver(monkeypatch):
    """Stand in for the extension lookup: `resolver(answer)` makes every lookup
    return `answer(attempt_number)`; returns the queries asked and the callable
    to hand a `ResolvedSource`."""
    monkeypatch.setattr(ResolvedSource, "RETRY_SECONDS", 0)

    def install(answer):
        queries: list[str] = []

        def look_up(query, max_height):
            queries.append(query)
            return answer(len(queries))

        return queries, look_up

    return install


def test_a_real_source_probes_clean(good):
    source = PlainSource(good)
    assert source.probe.video, "a video source must report a video stream"
    assert source.plan().width == 640


def test_the_probe_container_is_reused_not_reopened(good, monkeypatch):
    """One open for the whole start.

    The probe, the description and the PyAVSource each used to open the source
    separately - three requests for one stream, each a chance to be refused.
    """
    calls: list[str] = []
    real = pyav.open_container
    monkeypatch.setattr(pyav, "open_container", lambda s: calls.append(s) or real(s))
    source = PlainSource(good)
    assert len(calls) == 1, f"probing opened the source {len(calls)}x, want 1"
    source.configure(VIDEO_CODECS["H264"])
    opened, video = source.reader("video")
    assert len(calls) == 1, f"a reader re-opened a container it was handed: {calls}"
    frames = 0
    for _ in video.iter_packets():
        frames += 1
        if frames >= 3:
            break
    opened.close()
    assert frames == 3, f"a handed-over container produced {frames} frames"


def test_a_broken_source_names_the_reason():
    with pytest.raises(SourceUnavailable, match="cannot open"):
        PlainSource(BAD)


def test_a_lookup_returning_nothing_stops_immediately(resolver):
    queries, look_up = resolver(lambda attempt: None)
    with pytest.raises(NoSuchStream, match="no stream found"):
        ResolvedSource("some://query", look_up)
    assert len(queries) == 1, f"retried a resolver that found nothing: {queries}"


@pytest.mark.parametrize(
    "urls",
    [
        pytest.param(lambda good: Located(video=BAD), id="video"),
        pytest.param(
            lambda good: Located(video=good, audio=BAD),
            id="audio-checked-too",
        ),
    ],
)
def test_a_stream_that_will_not_open_is_retried_then_given_up(resolver, good, urls):
    queries, look_up = resolver(lambda attempt: urls(good))
    with pytest.raises(SourceUnavailable, match="none would open"):
        ResolvedSource("some://query", look_up)
    assert len(queries) == ResolvedSource.ATTEMPTS


def test_a_refusal_is_not_retried_as_if_the_url_had_expired(resolver):
    queries, _ = resolver(lambda attempt: None)

    def refuse(query, max_height):
        queries.append(query)
        raise NoSuchStream("nope")

    with pytest.raises(NoSuchStream, match="nope"):
        ResolvedSource("some://query", refuse)
    assert len(queries) == 1


def test_a_later_attempt_that_works_is_accepted(resolver, good):
    queries, look_up = resolver(
        lambda attempt: Located(video=BAD if attempt < 3 else good)
    )
    source = ResolvedSource("some://query", look_up)
    assert len(queries) == 3, f"gave up early or late: {len(queries)}"
    source.configure(VIDEO_CODECS["H264"])
    assert source.reader("video")[0] is not None, "an accepted source must open"


def test_two_senders_share_one_pipeline(good, monkeypatch):
    """Both senders ask for a reader at once and must share one source.

    Building a source opens a container and starts an encoder, and the two
    senders run on their own threads. Racing there gives two pipelines for one
    stream - one of them leaked and still decoding, both competing for the same
    CPU - which shows up only as "this used to be playable".
    """
    built: list[int] = []
    real = pyav.PyAVSource.__init__

    def counting(self, *args, **kwargs):
        built.append(1)
        return real(self, *args, **kwargs)

    monkeypatch.setattr(pyav.PyAVSource, "__init__", counting)
    source = PlainSource(good)
    source.configure(VIDEO_CODECS["H264"])
    barrier = threading.Barrier(2)

    def ask(media: str) -> None:
        barrier.wait()
        source.reader(media)

    threads = [threading.Thread(target=ask, args=(m,)) for m in ("video", "audio")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(built) == 1, f"{len(built)} pipelines built for one stream"


# -- a length only the container's header gives ---------------------------------------


@pytest.fixture(scope="module")
def mkv(tmp_path_factory) -> str:
    folder = tmp_path_factory.mktemp("mkv")
    return str(remux_to_mkv(make_clip(folder / "a.mp4", seconds=4.0), folder / "a.mkv"))


def test_a_matroska_file_has_a_length_though_its_streams_do_not_say(mkv):
    """Seeking, and reading ahead, both depend on knowing how long it is."""
    probe = PlainSource(mkv).probe
    assert [v.duration for v in probe.video] == [None]
    assert probe.container_duration == pytest.approx(4.0, abs=0.2)
    source = PlainSource(mkv)
    assert source.duration == pytest.approx(4.0, abs=0.2)
    assert source.seekable


def test_a_stream_that_does_not_seek_still_says_how_long_it_is(mkv, tmp_path):
    """What a torrent's matroska is to the player: the end of the file, where
    per-stream lengths are kept, is not where reading starts."""
    served = open(mkv, "rb").read()
    with serving(served) as url:
        source = PlainSource(url)
        assert source.duration == pytest.approx(4.0, abs=0.2)
        assert source.seekable


@pytest.mark.parametrize("ticks", [0, -9223372036854775808, None])
def test_an_open_ended_container_is_not_given_a_length(ticks):
    class Container:
        duration = ticks

    assert probe_container_duration(Container()) is None
