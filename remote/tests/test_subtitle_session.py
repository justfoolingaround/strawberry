"""The subtitles of one item: finding tracks, choosing one, reading it, dropping bad ones."""

import asyncio

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer
from av.stream import Disposition

from strawberry_remote.core.media.source import SubtitleFile
from strawberry_remote.subtitles import SubtitleSession, SubtitleUnavailable
from strawberry_remote.subtitles import constants as limits

from .support.subtitled import make_subtitled

SRT = "1\n00:00:01,000 --> 00:00:03,000\n{}\n"
NONE = Disposition(0)


def srt(text):
    return SRT.format(text)


@pytest.fixture
def folder(tmp_path):
    (tmp_path / "Film.mkv").write_bytes(b"")
    (tmp_path / "Other.mkv").write_bytes(b"")
    (tmp_path / "Film.en.srt").write_text(srt("english"))
    (tmp_path / "Film.ru.srt").write_text(srt("russian"))
    (tmp_path / "Film.forced.en.srt").write_text(srt("english forced"))
    (tmp_path / "Other.en.srt").write_text(srt("someone else's"))
    return tmp_path / "Film.mkv"


class Changes:
    def __init__(self):
        self.count = 0

    def __call__(self):
        self.count += 1


def session(mode="auto", languages=("en",)):
    changes = Changes()
    return SubtitleSession(mode=mode, languages=languages, changed=changes), changes


def shown(s, seconds=2.0):
    cues = s.burner._cues
    return [c.text for c in cues.active_at(seconds)] if cues is not None else None


async def settle(s):
    while s.loading:
        await asyncio.sleep(0.01)


async def test_files_named_for_the_media_are_the_tracks_and_english_is_picked(folder):
    s, _ = session()
    await s.open(media=folder, offered=[])
    assert [(t.language, t.forced) for t in s.tracks] == [
        ("en", False),
        ("en", True),
        ("ru", False),
    ]
    assert s.selected is not None and not s.selected.forced
    assert s.selected.language == "en"
    assert shown(s) == ["english"]


async def test_the_preferred_languages_are_tried_in_order(folder):
    s, _ = session(languages=("fr", "ru", "en"))
    await s.open(media=folder, offered=[])
    assert s.selected is not None and s.selected.language == "ru"
    assert shown(s) == ["russian"]


async def test_no_track_in_a_preferred_language_shows_nothing(folder):
    s, _ = session(languages=("ja",))
    await s.open(media=folder, offered=[])
    assert s.selected is None and shown(s) is None
    assert len(s.tracks) == 3


async def test_off_shows_nothing_and_a_track_id_shows_that_track(folder):
    s, _ = session(mode="off")
    await s.open(media=folder, offered=[])
    assert s.selected is None and shown(s) is None
    russian = next(t for t in s.tracks if t.language == "ru")
    s.choose(russian.id)
    await settle(s)
    assert s.selected == russian and shown(s) == ["russian"]
    s.choose("off")
    assert s.selected is None and shown(s) is None
    s.choose("auto")
    await settle(s)
    assert shown(s) == ["english"]


async def test_a_track_that_does_not_exist_is_refused_and_changes_nothing(folder):
    s, _ = session()
    await s.open(media=folder, offered=[])
    with pytest.raises(SubtitleUnavailable, match="no subtitle track 'nope'"):
        s.choose("nope")
    assert s.mode == "auto" and shown(s) == ["english"]


async def test_a_track_read_once_is_not_read_again(folder):
    s, _ = session()
    await s.open(media=folder, offered=[])
    english = s.selected
    (folder.parent / "Film.en.srt").write_text(srt("rewritten"))
    s.choose("off")
    s.choose("auto")
    assert s.selected == english and shown(s) == ["english"]


async def test_the_screen_is_told_whenever_what_is_shown_changes(folder):
    s, changes = session()
    await s.open(media=folder, offered=[])
    seen = changes.count
    assert seen > 0
    s.choose("off")
    assert changes.count > seen


async def test_a_file_that_will_not_read_is_dropped_from_the_offer(folder):
    (folder.parent / "Film.en.srt").write_bytes(b"\x00\x01 not subtitles at all")
    s, _ = session()
    await s.open(media=folder, offered=[])
    assert [t.language for t in s.tracks if not t.forced] == ["ru"]
    assert s.selected is None and shown(s) is None


async def test_a_huge_file_is_not_read(folder, monkeypatch):
    monkeypatch.setattr(limits, "MAX_FILE_BYTES", 10)
    from strawberry_remote.subtitles import session as module

    monkeypatch.setattr(module, "MAX_FILE_BYTES", 10)
    s, _ = session()
    await s.open(media=folder, offered=[])
    assert s.selected is None and not any(
        t.language == "en" and not t.forced for t in s.tracks
    )


async def test_embedded_streams_are_tracks_and_read_from_the_file(tmp_path):
    film = make_subtitled(
        tmp_path / "film.mkv",
        [("rus", "", NONE), ("eng", "", Disposition.default)],
    )
    s, _ = session()
    await s.open(media=film, offered=[])
    assert [t.language for t in s.tracks] == ["ru", "en"]
    assert s.selected is not None and s.selected.source == "embedded"
    assert shown(s, 1.0) == ["Hello 2 there"]


async def test_a_slow_track_does_not_hold_up_the_start_and_arrives_when_read(
    tmp_path, monkeypatch
):
    film = make_subtitled(tmp_path / "film.mkv", [("eng", "", NONE)])
    from strawberry_remote.subtitles import session as module

    def slow(path, location):
        import time

        time.sleep(0.4)
        return module_read(path, location)

    module_read = module.read_embedded
    monkeypatch.setattr(module, "read_embedded", slow)
    s, _ = session()
    await s.open(media=film, offered=[], wait=0.01)
    assert s.loading and shown(s, 1.0) is None
    await settle(s)
    assert shown(s, 1.0) == ["Hello 1 there"]


async def test_files_offered_by_the_extension_are_downloaded(tmp_path):
    async def handler(request):
        return web.Response(text=srt("from the torrent"))

    app = web.Application()
    app.router.add_get("/sub.srt", handler)
    async with TestServer(app) as server:
        url = str(server.make_url("/sub.srt"))
        s, _ = session()
        await s.open(
            media=None,
            offered=[SubtitleFile(url=url, name="Film.en.srt", language="en")],
        )
        assert [t.source for t in s.tracks] == ["extension"]
        assert shown(s) == ["from the torrent"]


async def test_a_download_that_fails_drops_the_track(tmp_path):
    async def refuse(request):
        return web.Response(status=404, text=srt("an error page that parses"))

    app = web.Application()
    app.router.add_get("/sub.srt", refuse)
    async with TestServer(app) as server:
        url = str(server.make_url("/sub.srt"))
        s, _ = session()
        await s.open(media=None, offered=[SubtitleFile(url=url, name="Film.en.srt")])
        assert s.tracks == () and s.selected is None


async def test_closing_stops_reading_and_drawing(folder):
    s, _ = session()
    await s.open(media=folder, offered=[])
    assert shown(s) == ["english"]
    s.close()
    assert shown(s) is None


async def test_a_download_over_the_limit_is_refused(monkeypatch):
    from strawberry_remote.subtitles import session as module

    monkeypatch.setattr(module, "MAX_FILE_BYTES", 40)

    async def big(request):
        return web.Response(text=srt("x" * 200))

    app = web.Application()
    app.router.add_get("/sub.srt", big)
    async with TestServer(app) as server:
        s, _ = session()
        await s.open(
            media=None,
            offered=[
                SubtitleFile(url=str(server.make_url("/sub.srt")), name="F.en.srt")
            ],
        )
        assert s.tracks == () and shown(s) is None


async def test_a_track_read_late_does_not_replace_the_one_chosen_since(
    tmp_path, monkeypatch
):
    film = make_subtitled(tmp_path / "film.mkv", [("eng", "", NONE)])
    from strawberry_remote.subtitles import session as module

    original = module.read_embedded

    def slow(path, location):
        import time

        time.sleep(0.3)
        return original(path, location)

    monkeypatch.setattr(module, "read_embedded", slow)
    s, _ = session()
    await s.open(media=film, offered=[], wait=0.01)
    assert s.loading
    s.choose("off")
    await asyncio.sleep(0.6)
    assert s.selected is None and shown(s, 1.0) is None
