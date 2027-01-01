"""The extension's side of holding torrents, subtitles, selections and error text."""

import asyncio

import pytest

from strawberry.ext.api import ExtensionError
from strawberry.ext.webtorrent import links
from strawberry.ext.webtorrent.engines import EngineError

from .test_torrent import MAGNET, SEASON, SUBBED, FakeEngine, torrents

OTHER = "magnet:?xt=urn:btih:" + "b" * 40
THIRD = "magnet:?xt=urn:btih:" + "c" * 40


def released(engine: FakeEngine) -> list[str]:
    return [asked[1] for asked in engine.asked if asked[0] == "release"]


async def test_the_torrent_playing_and_the_one_opened_ahead_stay_held():
    engine = FakeEngine(SEASON)
    extensions = torrents(engine)
    for url in (MAGNET, OTHER, links.select_one(MAGNET, 2)):
        _ = await extensions.streams(links.select_one(url, 0), max_height=720)
    assert released(engine) == [], "two torrents, however often played"
    _ = await extensions.streams(links.select_one(THIRD, 0), max_height=720)
    assert released(engine) == [OTHER], "the least recently played goes, not MAGNET"


async def test_a_failed_release_is_logged_and_playback_goes_on(logs):
    engine = FakeEngine(SEASON)

    async def refuse(link):
        raise EngineError("the torrent engine stopped")

    engine.release = refuse
    extensions = torrents(engine)
    for url in (MAGNET, OTHER, THIRD):
        streams = await extensions.streams(links.select_one(url, 0), max_height=720)
    assert streams is not None and streams.video == "http://127.0.0.1:1/0"
    assert any("could not release" in e.message for e in logs.at("WARNING"))


async def test_a_torrent_that_fails_to_play_is_not_held():
    engine = FakeEngine(SEASON, fail="no torrent information arrived")
    extensions = torrents(engine)
    with pytest.raises(ExtensionError):
        await extensions.streams(links.select_one(MAGNET, 0), max_height=720)
    assert engine.asked == [("inspect", MAGNET)]


async def test_subtitle_addresses_arrive_with_the_video_in_one_request():
    engine = FakeEngine(SUBBED)
    streams = await torrents(engine).streams(
        links.select_one(MAGNET, 0), max_height=720
    )
    assert [a for a in engine.asked if a[0] == "stream"] == [("stream", MAGNET, 0)]
    assert streams is not None and len(streams.subtitles) == 3


SECRETS = (
    "bad torrent magnet:?xt=urn:btih:abc&tr=udp%3A%2F%2Ft.example%3A1 via "
    + "udp://tracker.example:1337/announce?passkey=SECRET from 203.0.113.7, "
    + "peer [2001:db8::1]:6881, host seed.example.org:6881, hash "
    + "f" * 40
)


@pytest.mark.parametrize("operation", ["listing", "streams"])
async def test_what_went_wrong_reaches_the_person_without_links_or_addresses(
    operation, logs
):
    extensions = torrents(FakeEngine(SEASON, fail=SECRETS))
    with pytest.raises(ExtensionError) as failure:
        if operation == "listing":
            await extensions.listing(MAGNET, limit=5)
        else:
            await extensions.streams(links.select_one(MAGNET, 0), max_height=720)
    text = str(failure.value)
    assert text.startswith("bad torrent")
    for secret in (
        "magnet:",
        "btih",
        "tracker.example",
        "SECRET",
        "203.0.113.7",
        "2001:db8",
        "seed.example.org",
        "f" * 40,
    ):
        assert secret not in text and secret not in logs.text


async def test_a_failure_to_serve_the_file_reaches_the_person_without_links():
    engine = FakeEngine(SEASON)

    async def refuse(link, index, *, subtitles, timeout):
        raise EngineError(SECRETS)

    engine.stream = refuse
    with pytest.raises(ExtensionError) as failure:
        await torrents(engine).streams(links.select_one(MAGNET, 0), max_height=720)
    assert "SECRET" not in str(failure.value) and "magnet:" not in str(failure.value)


@pytest.mark.parametrize(
    ("select", "expected"),
    [("0%2C2", (0, 2)), ("1%2D3", (1, 2, 3)), ("2,2,1-2", (2, 1))],
)
def test_an_encoded_or_repeated_selection_means_what_it_says(select, expected):
    link = links.parse(f"{MAGNET}&so={select}")
    assert link.select == expected and link.base == MAGNET


def test_a_selection_cannot_name_more_files_than_the_limit(monkeypatch, logs):
    monkeypatch.setattr(links, "SELECTION_LIMIT", 5)
    assert links.parse(f"{MAGNET}&so=0-100000").select == (0, 1, 2, 3, 4)
    assert links.parse(f"{MAGNET}&so=7,0-100000").select == (7, 0, 1, 2, 3)
    assert any("more than 5 files" in e.message for e in logs.at("WARNING"))


def test_a_selection_of_exactly_the_limit_is_not_reported_as_cut(monkeypatch, logs):
    monkeypatch.setattr(links, "SELECTION_LIMIT", 3)
    assert links.parse(f"{MAGNET}&so=0-2").select == (0, 1, 2)
    assert not logs.at("WARNING")


async def test_a_selection_is_matched_against_the_files_the_torrent_has():
    listing = await torrents(FakeEngine(SEASON)).listing(
        f"{MAGNET}&so=2,0-1,40-9000", limit=10
    )
    assert listing is not None
    assert [links.parse(v.url).select for v in listing.videos] == [(0,), (2,)]


async def test_an_item_let_go_releases_its_torrent_once_no_other_file_holds_it():
    """The bug this catches: holds followed the last two requests, not playback,
    so stopping or skipping held on, and one file's end could drop another's."""
    engine = FakeEngine(SEASON)
    extensions = torrents(engine)
    first, second = links.select_one(MAGNET, 0), links.select_one(MAGNET, 2)
    for url in (first, second):
        _ = await extensions.streams(url, max_height=720)
    await extensions.release(first)
    assert released(engine) == [], "the other episode of the pack still plays"
    await extensions.release(second)
    assert released(engine) == [MAGNET]
    await extensions.release(second)
    assert released(engine) == [MAGNET], "let go once"


async def _never(*_args, **_kwargs):
    await asyncio.Event().wait()


async def _lost(*_args, **_kwargs):
    raise EngineError("the answer was lost on the way")


async def test_a_stream_request_that_fails_lets_go_of_what_the_bridge_may_hold():
    """The bridge may have held the torrent before its answer went missing."""
    engine = FakeEngine(SEASON)
    engine.stream = _lost
    extensions = torrents(engine)
    with pytest.raises(ExtensionError):
        await extensions.streams(links.select_one(MAGNET, 0), max_height=720)
    await asyncio.sleep(0.01)
    assert released(engine) == [MAGNET]


async def test_a_stream_request_given_up_on_lets_go_too():
    engine = FakeEngine(SEASON)
    engine.stream = _never
    extensions = torrents(engine)
    asking = asyncio.create_task(
        extensions.streams(links.select_one(MAGNET, 0), max_height=720)
    )
    await asyncio.sleep(0.05)
    _ = asking.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asking
    await asyncio.sleep(0.01)
    assert released(engine) == [MAGNET]


async def test_a_failed_request_keeps_a_torrent_that_playback_holds():
    engine = FakeEngine(SEASON)
    extensions = torrents(engine)
    _ = await extensions.streams(links.select_one(MAGNET, 0), max_height=720)
    engine.stream = _lost
    with pytest.raises(ExtensionError):
        await extensions.streams(links.select_one(MAGNET, 2), max_height=720)
    await asyncio.sleep(0.01)
    assert released(engine) == []
