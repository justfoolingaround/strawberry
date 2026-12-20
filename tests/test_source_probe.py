"""The source package: prove it opens before any of the Discord work starts.

yt-dlp hands out URLs that 403 or have already expired, and that only shows
when something opens them. Doing it after joining voice and binding a socket
means every failure leaves a half-built session behind.
"""

from __future__ import annotations

import threading

import pytest

import strawberry.core.media.source.pyav_source as pyav
from strawberry.core.media.codecs.specs import VIDEO_CODECS
from strawberry.core.media.source import (
    NoSuchStream,
    PlainSource,
    SourceUnavailable,
    YouTubeDLPSource,
)

from .support.media import make_clip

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
    """Stand in for yt-dlp: `resolver(answer)` makes every resolve return
    `answer(attempt_number)`; the queries it was asked are returned."""
    queries: list[str] = []

    def install(answer):
        def invoke(query, max_height=1080):
            queries.append(query)
            return answer(len(queries))

        monkeypatch.setattr(YouTubeDLPSource, "RETRY_SECONDS", 0)
        monkeypatch.setattr(YouTubeDLPSource, "invoke", staticmethod(invoke))
        return queries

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


def test_ytdlp_returning_nothing_stops_immediately(resolver):
    queries = resolver(lambda attempt: None)
    with pytest.raises(NoSuchStream, match="found no stream"):
        YouTubeDLPSource("some://query")
    assert len(queries) == 1, f"retried a resolver that found nothing: {queries}"


@pytest.mark.parametrize(
    "urls",
    [
        pytest.param(lambda good: {"video": BAD}, id="video"),
        pytest.param(
            lambda good: {"video": good, "audio": BAD},
            id="audio-checked-too",
        ),
    ],
)
def test_a_stream_that_will_not_open_is_retried_then_given_up(resolver, good, urls):
    queries = resolver(lambda attempt: urls(good))
    with pytest.raises(SourceUnavailable, match="none would open"):
        YouTubeDLPSource("some://query")
    assert len(queries) == YouTubeDLPSource.ATTEMPTS


def test_a_later_attempt_that_works_is_accepted(resolver, good):
    queries = resolver(lambda attempt: {"video": BAD if attempt < 3 else good})
    source = YouTubeDLPSource("some://query")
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
