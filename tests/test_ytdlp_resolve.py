"""How yt-dlp is asked, and how its refusals are reported."""

from __future__ import annotations

import pytest
from yt_dlp.utils import DownloadError

from strawberry.core.media.source import YouTubeDLPSource
from strawberry.core.media.source.resolve import ytdlp as module
from strawberry.core.media.source.resolve.ytdlp import ResolveFailed, _reason


class FakeYoutubeDL:
    """Stands in for `yt_dlp.YoutubeDL`: records how it was asked, answers or fails."""

    answer: object = None
    failure: str | None = None
    asked: list[tuple[str, dict]] = []

    def __init__(self, params):
        self.params = dict(params)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return None

    def extract_info(self, url, *, download):
        assert download is True, "as the command line asks: simulated, not skipped"
        type(self).asked.append((url, self.params))
        if type(self).failure is not None:
            raise DownloadError(type(self).failure)
        return type(self).answer


READ_CONFIG = module._configured.__wrapped__  # uncached, and not the stub below


@pytest.fixture(autouse=True)
def _no_user_config(monkeypatch):
    """The developer's own yt-dlp config must not leak into these."""
    monkeypatch.setattr(module, "_configured", lambda: {})


def test_the_users_yt_dlp_config_is_read_like_the_command_line_reads_it(
    tmp_path, monkeypatch
):
    config = tmp_path / "yt-dlp"
    config.mkdir()
    (config / "config").write_text(
        "--extractor-args youtube:player_client=visionos\n--js-runtimes deno\n"
    )
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path))
    read = READ_CONFIG()
    assert read["extractor_args"] == {"youtube": {"player_client": ["visionos"]}}
    assert "deno" in read["js_runtimes"]


def answering(monkeypatch, answer=None, failure=None):
    FakeYoutubeDL.answer, FakeYoutubeDL.failure, FakeYoutubeDL.asked = (
        answer,
        failure,
        [],
    )
    monkeypatch.setattr(module.yt_dlp, "YoutubeDL", FakeYoutubeDL)
    return FakeYoutubeDL.asked


def test_yt_dlps_own_reason_is_what_the_user_sees(monkeypatch):
    answering(
        monkeypatch,
        failure="ERROR: [youtube] abc123: Video unavailable. This video is private",
    )
    with pytest.raises(ResolveFailed) as raised:
        YouTubeDLPSource.invoke("https://youtu.be/abc123")
    assert str(raised.value) == "Video unavailable. This video is private"


def test_a_refusal_is_not_retried_as_if_the_url_had_expired(monkeypatch):
    asked = answering(monkeypatch, failure="ERROR: nope")
    monkeypatch.setattr(YouTubeDLPSource, "RETRY_SECONDS", 10)
    with pytest.raises(ResolveFailed, match="nope"):
        YouTubeDLPSource("https://youtu.be/x")
    assert len(asked) == 1


def test_it_asks_for_one_video_and_reads_title_and_urls(monkeypatch):
    asked = answering(
        monkeypatch,
        {
            "title": "A Title",
            "requested_formats": [
                {"url": "https://v.example/video"},
                {"url": "https://a.example/audio"},
            ],
        },
    )
    media = YouTubeDLPSource.invoke("https://youtu.be/x&list=PL1")
    assert media == {
        "video": "https://v.example/video",
        "audio": "https://a.example/audio",
        "title": "A Title",
    }
    url, params = asked[0]
    assert url == "https://youtu.be/x&list=PL1"
    assert params["noplaylist"] is True, "a playlist link must not resolve the playlist"
    assert params["format"] == module.format_for()


@pytest.mark.parametrize(
    ("answer", "media"),
    [
        (
            {"title": "T", "url": "https://v.example/all"},
            {"video": "https://v.example/all", "title": "T"},
        ),
        ({"title": "T", "url": "rtmp://x"}, None),
    ],
    ids=["a muxed url has no audio entry", "a non-http url is no stream"],
)
def test_one_url_answers_are_read_or_refused(monkeypatch, answer, media):
    answering(monkeypatch, answer)
    assert YouTubeDLPSource.invoke("q") == media


@pytest.mark.parametrize(
    ("stderr", "expected"),
    [
        (
            "ERROR: [generic] page: Unable to download webpage: HTTP Error 404",
            "Unable to download webpage: HTTP Error 404",
        ),
        ("ERROR: Unsupported URL: x", "Unsupported URL: x"),
        ("", "unknown error"),
        ("something else\nwent wrong", "went wrong"),
    ],
)
def test_reason_extraction(stderr, expected):
    assert _reason(stderr) == expected


def test_it_prefers_plain_https_over_hls_and_premium_renditions():
    """The 'Premium' HLS rendition outranks everything at 1080p and cannot be
    opened; the selector must reach the progressive files before it."""
    assert module.FORMAT.index("protocol^=http") < module.FORMAT.index(
        "/bestvideo[height<=1080]+bestaudio"
    )
    assert "format_note!*=Premium" in module.FORMAT
    assert module.FORMAT.endswith("/best[height<=1080]")


def test_error_text_does_not_carry_signed_urls():
    long = "https://manifest.googlevideo.com/api/" + "x" * 900 + "/index.m3u8"
    text = module._brief(
        f"cannot open {long!r}: [Errno 5] Input/output error: {long!r}"
    )
    assert "xxxx" not in text
    assert text.count("<manifest.googlevideo.com>") == 2
    assert len(text) < 140


PLAYLIST = {
    "title": "Road trip",
    "entries": [
        {
            "id": "aaa",
            "url": "https://www.youtube.com/watch?v=aaa",
            "title": "One",
            "duration": 61,
        },
        None,
        {"id": "bbb", "title": "Two"},
        {"url": "ftp://nope", "title": "Not http"},
        {"id": "ccc", "url": "https://www.youtube.com/watch?v=ccc", "title": "Three"},
    ],
}


def test_a_playlist_is_listed_as_pages_not_streams(monkeypatch):
    asked = answering(monkeypatch, PLAYLIST)
    listing = module.list_videos("https://www.youtube.com/playlist?list=PL1")
    assert listing.title == "Road trip"
    assert [v.title for v in listing.videos] == ["One", "Two", "Three"]
    assert listing.videos[0].duration == 61
    assert listing.videos[1].url == "https://www.youtube.com/watch?v=bbb"
    _, params = asked[0]
    assert params["extract_flat"] == "in_playlist" and params["noplaylist"] is False
    assert "format" not in params


def test_a_long_playlist_is_cut_and_says_so(monkeypatch):
    entries = [{"id": str(n), "title": str(n)} for n in range(10)]
    answering(monkeypatch, {"entries": entries})
    listing = module.list_videos("https://example.com/p", limit=4)
    assert len(listing.videos) == 4 and listing.truncated


def test_a_link_that_is_one_video_lists_as_one(monkeypatch):
    answering(monkeypatch, {"title": "Solo", "webpage_url": "https://example.com/solo"})
    listing = module.list_videos("https://example.com/solo")
    assert [v.url for v in listing.videos] == ["https://example.com/solo"]


def test_a_listing_failure_is_yt_dlps_reason(monkeypatch):
    answering(
        monkeypatch, failure="ERROR: [youtube:tab] PL1: The playlist does not exist."
    )
    with pytest.raises(ResolveFailed, match="does not exist"):
        module.list_videos("https://www.youtube.com/playlist?list=PL1")


@pytest.mark.parametrize(
    ("url", "playlist"),
    [
        ("https://www.youtube.com/playlist?list=PL1", True),
        ("https://www.youtube.com/watch?v=abc&list=PL1", False),
        ("https://www.youtube.com/watch?v=abc", False),
        ("https://www.youtube.com/@chan/videos", False),
    ],
)
def test_which_links_are_playlists(url, playlist):
    assert module.is_playlist_url(url) is playlist
