"""How yt-dlp is asked, and how its refusals are reported."""

from __future__ import annotations

import pytest
from yt_dlp.utils import DownloadError

from strawberry_remote.ext.yt_dlp import constants, engine, parsing
from strawberry_remote.ext.yt_dlp.engine import ResolveFailed, _reason
from strawberry_remote.ext.yt_dlp.parsing import locate
from strawberry_remote.media import Located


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


READ_CONFIG = engine._configured.__wrapped__  # uncached, and not the stub below


@pytest.fixture(autouse=True)
def _no_user_config(monkeypatch):
    """The developer's own yt-dlp config must not leak into these."""
    monkeypatch.setattr(engine, "_configured", lambda: {})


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
    monkeypatch.setattr(engine.yt_dlp, "YoutubeDL", FakeYoutubeDL)
    return FakeYoutubeDL.asked


def test_yt_dlps_own_reason_is_what_the_user_sees(monkeypatch):
    answering(
        monkeypatch,
        failure="ERROR: [youtube] abc123: Video unavailable. This video is private",
    )
    with pytest.raises(ResolveFailed) as raised:
        locate("https://youtu.be/abc123")
    assert str(raised.value) == "Video unavailable. This video is private"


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
    media = locate("https://youtu.be/x&list=PL1")
    assert media == Located(
        video="https://v.example/video",
        audio="https://a.example/audio",
        title="A Title",
    )
    url, params = asked[0]
    assert url == "https://youtu.be/x&list=PL1"
    assert params["noplaylist"] is True, "a playlist link must not resolve the playlist"
    assert params["format"] == constants.format_for()


@pytest.mark.parametrize(
    ("answer", "media"),
    [
        (
            {"title": "T", "url": "https://v.example/all"},
            Located(video="https://v.example/all", title="T"),
        ),
        ({"title": "T", "url": "rtmp://x"}, None),
    ],
    ids=["a muxed url has no audio entry", "a non-http url is no stream"],
)
def test_one_url_answers_are_read_or_refused(monkeypatch, answer, media):
    answering(monkeypatch, answer)
    assert locate("q") == media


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
    assert constants.FORMAT.index("protocol^=http") < constants.FORMAT.index(
        "/bestvideo[height<=1080]+bestaudio"
    )
    assert "format_note!*=Premium" in constants.FORMAT
    assert constants.FORMAT.endswith("/best[height<=1080]")


def test_error_text_does_not_carry_signed_urls():
    long = "https://manifest.googlevideo.com/api/" + "x" * 900 + "/index.m3u8"
    text = engine.brief(f"cannot open {long!r}: [Errno 5] Input/output error: {long!r}")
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
    listing = parsing.list_videos("https://www.youtube.com/playlist?list=PL1")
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
    listing = parsing.list_videos("https://example.com/p", limit=4)
    assert len(listing.videos) == 4 and listing.truncated


def test_a_link_that_is_one_video_lists_as_one(monkeypatch):
    answering(monkeypatch, {"title": "Solo", "webpage_url": "https://example.com/solo"})
    listing = parsing.list_videos("https://example.com/solo")
    assert [v.url for v in listing.videos] == ["https://example.com/solo"]


def test_a_listing_failure_is_yt_dlps_reason(monkeypatch):
    answering(
        monkeypatch, failure="ERROR: [youtube:tab] PL1: The playlist does not exist."
    )
    with pytest.raises(ResolveFailed, match="does not exist"):
        parsing.list_videos("https://www.youtube.com/playlist?list=PL1")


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
    assert parsing.is_playlist_url(url) is playlist


def test_unusable_library_or_missing_options_are_reported(monkeypatch):
    with pytest.raises(ResolveFailed, match="extraction API"):
        engine._library(object())
    monkeypatch.setattr(engine.yt_dlp, "parse_options", lambda: object())
    with pytest.raises(ResolveFailed, match="configuration"):
        READ_CONFIG()


@pytest.mark.parametrize(
    "entries",
    [
        [],
        [{"url": "https://example.org/1"}],
        [{"url": "https://example.org/1", "title": "Title", "duration": 34}],
    ],
)
async def test_page_metadata_reads_only_one_video(monkeypatch, entries):
    from strawberry_remote.ext.api import MediaInfo
    from strawberry_remote.ext.yt_dlp.extension import YtDlp

    asked = answering(monkeypatch, {"entries": entries})
    result = await YtDlp().metadata("https://example.org/watch")
    assert result == (
        MediaInfo(title="Title", duration=34)
        if entries and "title" in entries[0]
        else None
    )
    assert asked[0][1]["noplaylist"] is True
    assert asked[0][1]["playlistend"] == 2


def test_the_headers_and_protocol_yt_dlp_names_are_kept_for_the_player(monkeypatch):
    answering(
        monkeypatch,
        {
            "title": "T",
            "requested_formats": [
                {
                    "url": "https://v.example/video.m3u8",
                    "protocol": "m3u8_native",
                    "http_headers": {"Referer": "https://site.example/", "N": 3},
                },
                {"url": "https://a.example/audio", "protocol": "https"},
            ],
        },
    )
    media = locate("q")
    assert media is not None
    assert media.headers == {"Referer": "https://site.example/"}, (
        "only text headers are kept"
    )
    assert media.hls is True


def test_a_plain_download_is_not_marked_as_hls(monkeypatch):
    answering(
        monkeypatch,
        {"url": "https://v.example/f.mp4", "protocol": "https", "http_headers": None},
    )
    media = locate("q")
    assert media is not None
    assert (media.hls, dict(media.headers)) == (False, {})


TWO_FILES = {
    "title": "A Title",
    "requested_formats": [
        {"url": "https://v.example/video"},
        {"url": "https://a.example/audio"},
    ],
}


def test_a_finished_video_skips_the_live_only_manifests_and_keeps_the_users_args(
    monkeypatch,
):
    monkeypatch.setattr(
        engine,
        "_configured",
        lambda: {"extractor_args": {"youtube": {"player_client": ["visionos"]}}},
    )
    asked = answering(monkeypatch, TWO_FILES)
    _ = locate("https://youtu.be/x", finished=True)
    _, params = asked[0]
    assert params["extractor_args"] == {
        "youtube": {"player_client": ["visionos"], "skip": ["hls"]}
    }


def test_a_video_that_may_be_live_is_looked_up_as_the_user_configured_it(monkeypatch):
    mine = {"extractor_args": {"youtube": {"player_client": ["visionos"]}}}
    monkeypatch.setattr(engine, "_configured", lambda: mine)
    asked = answering(monkeypatch, TWO_FILES)
    _ = locate("https://youtu.be/x")
    _, params = asked[0]
    assert params["extractor_args"] == {"youtube": {"player_client": ["visionos"]}}
    assert mine == {"extractor_args": {"youtube": {"player_client": ["visionos"]}}}, (
        "the user's own settings are never changed in place"
    )


def test_without_settings_of_the_users_own_a_finished_video_still_skips(monkeypatch):
    asked = answering(monkeypatch, TWO_FILES)
    _ = locate("https://youtu.be/x", finished=True)
    _, params = asked[0]
    assert params["extractor_args"] == {"youtube": {"skip": ["hls"]}}


def _caption(ext, url, **fields):
    return {"ext": ext, "url": url, "__yt_dlp_client": "web", **fields}


def test_captions_come_once_a_language_in_the_format_that_keeps_their_looks():
    files = parsing.captions_of(
        parsing.Resolved.model_validate(
            {
                "subtitles": {
                    "de": [
                        _caption("json3", "https://y.test/de?fmt=json3"),
                        _caption("vtt", "https://y.test/de?fmt=vtt"),
                        _caption("srv3", "https://y.test/de?fmt=srv3", name="German"),
                    ],
                    "en": [
                        _caption(
                            "srt", "https://a.test/en.srt", http_headers={"A": "b"}
                        )
                    ],
                    "live_chat": [_caption("json", "https://y.test/chat")],
                    "xx": [_caption("srt", "file:///etc/passwd"), "nonsense"],
                    "yy": None,
                },
                "automatic_captions": {
                    "en": [_caption("srv3", "https://y.test/a?lang=en")],
                    "de": [_caption("srv3", "https://y.test/a?lang=en&tlang=de")],
                    "fr": [_caption("srv3", "https://y.test/api/timedtext?lang=fr")],
                    "en-orig": [_caption("srv3", "https://y.test/a?lang=en")],
                    "ne": [_caption("srv3", "https://y.test/api/timedtext?kind=asr")],
                },
            }
        )
    )
    assert [(f.language, f.format, f.made) for f in files] == [
        ("de", "srv3", "people"),
        ("en", "srt", "people"),
        ("fr", "srv3", "people"),
        ("en", "srv3", "speech"),
        ("ne", "srv3", "speech"),
        ("de", "srv3", "translation"),
    ]
    assert (files[0].name, files[1].headers) == ("German", {"A": "b"})


@pytest.mark.parametrize("odd", [None, [], "no", {"en": "no"}, {"en": [1]}])
def test_odd_captions_never_cost_the_video(odd):
    resolved = parsing.Resolved.model_validate(
        {"url": "https://v.test/v.mp4", "subtitles": odd, "automatic_captions": odd}
    )
    assert parsing.captions_of(resolved) == ()
