"""Torrents: what a link means, how the extension lists and plays, and the engine."""

import asyncio
import hashlib
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from strawberry_remote.core.media.subtitles import is_forced
from strawberry_remote.ext.api import ExtensionError
from strawberry_remote.ext.registry import Extensions, load_extensions
from strawberry_remote.ext.webtorrent import links
from strawberry_remote.ext.webtorrent.engines import (
    EngineError,
    TorrentFile,
    TorrentInfo,
    TorrentStream,
)
from strawberry_remote.ext.webtorrent.engines.webtorrent import WebTorrentEngine
from strawberry_remote.ext.webtorrent.extension import TorrentExtension

from .support.extensions import discovered_one, of

STUB = Path(__file__).parent / "fixtures" / "webtorrent" / "stub.mjs"
MAGNET = "magnet:?xt=urn:btih:" + "a" * 40 + "&dn=Big+Film&tr=udp%3A%2F%2Ft.example%3A1"

needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="needs Node")


def stub_hash(link: str) -> str:
    """The info hash the stub library gives `link`."""
    return hashlib.sha1(link.encode()).hexdigest()


@pytest.mark.parametrize(
    ("select", "expected"),
    [("5", (5,)), ("0,2,4-6", (0, 2, 4, 5, 6)), ("x,3", (3,)), ("6-4", ())],
)
def test_a_selection_is_numbers_and_ranges(select, expected):
    assert links.parse(f"{MAGNET}&so={select}").select == expected


def test_a_magnet_without_a_selection_means_the_whole_torrent_and_keeps_its_name():
    link = links.parse(MAGNET)
    assert link.select is None and link.name == "Big Film" and link.base == MAGNET


def test_narrowing_to_one_file_gives_a_link_that_stands_alone():
    one = links.select_one(MAGNET, 3)
    assert one.endswith("&so=3")
    parsed = links.parse(one)
    assert parsed.select == (3,)
    assert parsed.base == MAGNET, "the engine is always given the whole torrent"


def test_a_torrent_file_link_carries_its_selection_in_the_fragment():
    url = "https://x.example/a.torrent?token=1"
    one = links.select_one(url, 2)
    assert one == url + "#so=2"
    parsed = links.parse(one)
    assert (parsed.base, parsed.select) == (url, (2,))


def test_only_video_files_are_media():
    """A file of sound alone was offered and then failed to open: it has no
    picture, and every source needs one."""

    def file(path):
        return TorrentFile(index=0, path=path, size=1)

    assert all(links.is_media(file(p)) for p in ["a/b.MKV", "y.webm", "z.ts"])
    assert not any(
        links.is_media(file(p))
        for p in ["a.srt", "b.jpg", "c.nfo", "d", "x.mp3", "s.flac", "t.opus"]
    )
    assert links.title_of(file("Show/S01E02 - Pilot.mkv")) == "Pilot · S1 E2"


class FakeEngine:
    def __init__(self, files, fail=None, missing=()):
        self.info = TorrentInfo(
            info_hash="a" * 40,
            name="Big Film",
            files=tuple(
                TorrentFile(index=i, path=p, size=s) for i, (p, s) in enumerate(files)
            ),
        )
        self.fail = fail
        self.missing = frozenset(missing)
        self.asked: list[tuple] = []
        self.closed = False

    async def inspect(self, link, *, timeout):
        self.asked.append(("inspect", link))
        if self.fail:
            raise EngineError(self.fail)
        return self.info

    async def stream(self, link, index, *, subtitles, timeout):
        self.asked.append(("stream", link, index))
        if self.fail:
            raise EngineError(self.fail)
        return TorrentStream(
            url=f"http://127.0.0.1:1/{index}",
            subtitles=tuple(
                (i, f"http://127.0.0.1:1/{i}")
                for i in subtitles
                if i not in self.missing
            ),
        )

    async def release(self, link):
        self.asked.append(("release", link))

    async def close(self):
        self.closed = True


SEASON = [
    ("Show/E01.mkv", 700),
    ("Show/E01.en.srt", 5),
    ("Show/E02.mkv", 900),
    ("Show/poster.jpg", 3),
]


def torrents(engine):
    return Extensions(
        [of(TorrentExtension(engine), "webtorrent", hosts=(), schemes=("magnet",))]
    )


async def test_a_magnet_is_claimed_and_known_to_hold_many_before_anything_is_read():
    extensions = torrents(FakeEngine(SEASON))
    assert extensions.claim(MAGNET).id == "webtorrent"
    assert await extensions.multiple(MAGNET) is True
    assert await extensions.multiple(links.select_one(MAGNET, 2)) is False


async def test_the_name_in_the_link_is_known_at_once_but_only_for_the_whole_torrent():
    extensions = torrents(FakeEngine(SEASON))
    assert (await extensions.peek(MAGNET)).title == "Big Film"
    assert await extensions.peek(links.select_one(MAGNET, 0)) is None
    assert await extensions.peek("magnet:?xt=urn:btih:" + "b" * 40) is None


async def test_listing_offers_the_media_files_each_as_a_link_that_stands_alone():
    engine = FakeEngine(SEASON)
    listing = await torrents(engine).listing(MAGNET, limit=10)
    assert listing.title == "Big Film" and not listing.truncated
    assert [v.title for v in listing.videos] == ["E01", "E02"]
    assert [links.parse(v.url).select for v in listing.videos] == [(0,), (2,)]
    assert engine.asked == [("inspect", MAGNET)]


async def test_a_listing_is_cut_at_the_limit_and_says_so():
    listing = await torrents(FakeEngine(SEASON)).listing(MAGNET, limit=1)
    assert [v.title for v in listing.videos] == ["E01"] and listing.truncated


async def test_a_torrent_of_one_film_has_no_title_of_its_own_to_show():
    listing = await torrents(FakeEngine([("Film.mkv", 9), ("Film.srt", 1)])).listing(
        MAGNET, limit=5
    )
    assert listing.title is None and [v.title for v in listing.videos] == ["Film"]


async def test_one_file_of_a_torrent_plays_that_file():
    engine = FakeEngine(SEASON)
    streams = await torrents(engine).streams(
        links.select_one(MAGNET, 2), max_height=720
    )
    assert streams.video == "http://127.0.0.1:1/2" and streams.title == "E02"
    assert ("stream", MAGNET, 2) in engine.asked


async def test_a_whole_torrent_played_directly_plays_its_biggest_media_file():
    streams = await torrents(FakeEngine(SEASON)).streams(MAGNET, max_height=720)
    assert streams.video == "http://127.0.0.1:1/2"


async def test_a_selection_of_something_that_is_not_media_is_refused():
    extensions = torrents(FakeEngine(SEASON))
    with pytest.raises(ExtensionError, match="no video or audio"):
        await extensions.streams(links.select_one(MAGNET, 3), max_height=720)


async def test_what_the_engine_says_went_wrong_is_what_the_person_reads():
    extensions = torrents(FakeEngine(SEASON, fail="no torrent information arrived"))
    with pytest.raises(ExtensionError, match="no torrent information arrived"):
        await extensions.listing(MAGNET, limit=5)
    with pytest.raises(ExtensionError, match="no torrent information arrived"):
        await extensions.streams(links.select_one(MAGNET, 0), max_height=720)
    assert await extensions.metadata(MAGNET) is None, (
        "facts are optional, playing is not"
    )


async def test_metadata_names_the_file_when_one_is_chosen_else_the_torrent():
    extensions = torrents(FakeEngine(SEASON))
    assert (await extensions.metadata(MAGNET)).title == "Big Film"
    assert (await extensions.metadata(links.select_one(MAGNET, 2))).title == "E02"


async def test_closing_the_extension_stops_the_engine():
    engine = FakeEngine(SEASON)
    extensions = torrents(engine)
    await extensions.load("webtorrent")
    await extensions.close()
    assert engine.closed


async def test_without_the_webtorrent_library_the_extension_says_how_to_get_it(
    monkeypatch,
):
    monkeypatch.setattr(WebTorrentEngine, "discover", classmethod(lambda cls: None))
    extensions = Extensions([discovered_one("webtorrent")])
    with pytest.raises(ExtensionError, match="bun add -g webtorrent-cli"):
        await extensions.load("webtorrent")


def test_the_extension_is_built_in_and_claims_magnets_and_torrent_files_before_the_web():
    extensions = load_extensions()
    assert extensions.claim(MAGNET).id == "webtorrent"
    assert extensions.claim("https://x.example/f.torrent").id == "webtorrent"
    assert extensions.claim("https://x.example/f.torrent?a=1#so=1").id == "webtorrent"
    assert extensions.claim("https://x.example/page").id == "web"


@pytest.fixture
async def engine(tmp_path):
    made = WebTorrentEngine(shutil.which("node") or "node", STUB, tmp_path / "store")
    yield made
    await made.close()


@needs_node
async def test_the_engine_lists_files_and_gives_an_address_through_the_bridge(engine):
    link = "magnet:?xt=urn:btih:" + "a" * 40
    info = await engine.inspect(link, timeout=10)
    assert info.name == "Stub" and info.info_hash == stub_hash(link)
    assert [(f.index, f.path, f.size) for f in info.files] == [
        (0, "Stub/Movie.mkv", 1000),
        (1, "Stub/Movie.en.srt", 2000),
        (2, "Stub/readme.txt", 3000),
        (3, "Stub/Extra.mkv", 4000),
    ]
    stream = await engine.stream(link, 0, subtitles=(1,), timeout=10)
    origin, _, path = stream.url.rpartition("/webtorrent/")
    assert origin.startswith("http://127.0.0.1:")
    assert path == f"{stub_hash(link)}/Stub/Movie.mkv"
    assert stream.subtitles == ((1, f"{origin}/webtorrent/{path[:-3]}en.srt"),)


@needs_node
async def test_a_file_the_torrent_does_not_have_is_an_error_in_words(engine):
    with pytest.raises(EngineError, match="no file number 9"):
        await engine.stream("magnet:?xt=urn:btih:x", 9, subtitles=(), timeout=10)


@needs_node
async def test_a_torrent_that_errors_or_never_answers_is_reported_not_waited_for(
    engine,
):
    with pytest.raises(EngineError, match="bad torrent"):
        await engine.inspect("magnet:broken", timeout=10)
    with pytest.raises(
        EngineError, match=r"no torrent information arrived within 0\.3 seconds"
    ):
        await engine.inspect("magnet:silent", timeout=0.3)
    info = await engine.inspect("magnet:?xt=urn:btih:ok", timeout=10)
    assert info.name == "Stub", "one bad torrent does not break the engine"


@needs_node
async def test_an_engine_whose_process_died_starts_a_new_one(engine):
    _ = await engine.inspect("magnet:?xt=urn:btih:ok", timeout=10)
    engine._process.kill()
    await engine._process.wait()
    info = await engine.inspect("magnet:?xt=urn:btih:ok", timeout=10)
    assert info.name == "Stub"


@needs_node
async def test_closing_stops_the_process_and_deletes_what_was_downloaded(tmp_path):
    owned = WebTorrentEngine(shutil.which("node") or "node", STUB)
    _ = await owned.inspect("magnet:?xt=urn:btih:ok", timeout=10)
    folder = owned._directory
    assert folder is not None and folder.exists()
    process = owned._process
    await owned.close()
    await owned.close()
    assert process.returncode is not None and not folder.exists()


def test_no_engine_is_offered_when_node_or_the_library_is_missing(monkeypatch):
    monkeypatch.setattr("shutil.which", lambda name: None)
    assert WebTorrentEngine.discover() is None


def test_the_library_is_found_beside_the_cli_or_where_the_environment_says(
    tmp_path, monkeypatch
):
    from strawberry_remote.ext.webtorrent.engines import webtorrent as module

    library = tmp_path / "node_modules" / "webtorrent" / "index.js"
    library.parent.mkdir(parents=True)
    library.write_text("")
    cli = tmp_path / "node_modules" / "webtorrent-cli" / "bin" / "cmd.js"
    cli.parent.mkdir(parents=True)
    cli.write_text("")
    link = tmp_path / "bin" / "webtorrent"
    link.parent.mkdir()
    link.symlink_to(cli)
    monkeypatch.delenv(module.MODULE_ENV, raising=False)
    monkeypatch.setattr("shutil.which", lambda name: str(link))
    assert module.find_module() == library
    monkeypatch.setenv(module.MODULE_ENV, str(STUB))
    assert module.find_module() == STUB
    monkeypatch.setenv(module.MODULE_ENV, str(tmp_path / "nowhere.js"))
    assert module.find_module() is None


EPISODES = [
    ("Show/S01E1.mkv", 5),
    ("Show/S01E2.mkv", 5),
    ("Show/S01E10.mkv", 5),
    ("Show/S01E2.en.srt", 1),
    ("Show/extras/making of.mp4", 5),
]


async def after(files, index):
    extensions = torrents(FakeEngine(files))
    found = await extensions.following(links.select_one(MAGNET, index))
    return None if found is None else (links.parse(found.url).select, found.title)


async def test_the_next_episode_is_the_next_file_in_the_order_a_person_names_them():
    assert await after(EPISODES, 0) == ((1,), "S01E2")
    assert await after(EPISODES, 1) == ((2,), "S01E10"), "E2 comes before E10"
    assert await after(EPISODES, 2) == ((4,), "making of")


async def test_the_last_file_has_nothing_after_it():
    assert await after(EPISODES, 4) is None


async def test_nothing_follows_a_link_that_does_not_name_one_file():
    extensions = torrents(FakeEngine(EPISODES))
    assert await extensions.following(MAGNET) is None
    assert await extensions.following(MAGNET + "&so=0,1") is None


async def test_a_selection_that_is_not_media_has_nothing_after_it():
    assert await after(EPISODES, 3) is None


async def test_autoplay_failing_to_read_the_torrent_is_no_error_for_the_caller():
    extensions = torrents(FakeEngine(EPISODES, fail="no torrent information arrived"))
    assert await extensions.following(links.select_one(MAGNET, 0)) is None


async def test_multiple_selected_files_are_listed_and_do_not_autoplay():
    extensions = torrents(FakeEngine(SEASON))
    url = MAGNET + "&so=0,2"
    assert await extensions.multiple(url)
    listing = await extensions.listing(url, limit=2)
    assert [v.title for v in listing.videos] == ["E01", "E02"]
    assert await extensions.following(url) is None


@needs_node
async def test_concurrent_calls_share_a_bridge_and_close_reaps_it(engine, logs):
    answers = await asyncio.gather(
        *(engine.inspect(MAGNET, timeout=10) for _ in range(5))
    )
    assert len(answers) == 5 and all(a.name == "Stub" for a in answers)
    await engine.stream(MAGNET, 0, subtitles=(), timeout=10)
    tasks = tuple(engine._tasks)
    await engine.close()
    assert len(tasks) == 2 and all(task.done() for task in tasks)
    assert logs.text.count("bridge started") == 1
    assert logs.text.count("torrent added") == 1
    assert f"inspected torrent {stub_hash(MAGNET)[:8]}" in logs.text
    assert f"streaming torrent {stub_hash(MAGNET)[:8]} file 0" in logs.text
    assert "bridge stopped" in logs.text and logs.text.count("client destroyed") == 1
    assert not logs.at("WARNING")
    assert "magnet:" not in logs.text and "tr=" not in logs.text


@needs_node
async def test_restart_reaps_tasks_and_owned_folder(logs):
    engine = WebTorrentEngine("node", STUB)
    try:
        await engine.inspect(MAGNET, timeout=10)
        folder = engine._directory
        tasks = tuple(engine._tasks)
        engine._process.kill()
        await engine._process.wait()
        await engine.inspect(MAGNET, timeout=10)
        assert not folder.exists() and all(t.done() for t in tasks)
        assert any("unexpectedly" in e.message for e in logs.at("WARNING"))
    finally:
        await engine.close()


@pytest.mark.parametrize("node", ["missing-node-command", "node"])
@needs_node
async def test_failed_start_cleans_up_and_reports_once(node, tmp_path, logs):
    engine = WebTorrentEngine(node, tmp_path / "missing.mjs")
    with pytest.raises(EngineError, match="could not start"):
        await engine.inspect(MAGNET, timeout=10)
    assert engine._directory is None and engine._process is None and not engine._tasks
    assert len(logs.at("ERROR")) == 1 and not logs.at("WARNING")


@needs_node
async def test_request_timeout_drops_pending_and_preserves_user_folder(
    engine, monkeypatch
):
    from strawberry_remote.ext.webtorrent.engines import webtorrent

    folder = engine._directory
    folder.mkdir()
    await engine.inspect(MAGNET, timeout=10)
    monkeypatch.setattr(webtorrent, "ANSWER_GRACE_SECONDS", 0)
    with pytest.raises(EngineError, match="stopped responding"):
        await engine.inspect("magnet:silent", timeout=0)
    assert not engine._pending
    await engine.close()
    assert folder.exists()


@needs_node
def test_bridge_retries_failed_adds_retires_least_recent_and_closes_on_eof(tmp_path):
    from strawberry_remote.ext.webtorrent.constants import BRIDGE

    with subprocess.Popen(
        ["node", str(BRIDGE), str(STUB), str(tmp_path)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    ) as bridge:
        assert json.loads(bridge.stdout.readline()) == {"ready": True}

        def ask(link, op="inspect"):
            bridge.stdin.write(
                json.dumps(dict(id=1, op=op, link=link, timeoutMs=100)) + "\n"
            )
            bridge.stdin.flush()
            return json.loads(bridge.stdout.readline())

        bridge.stdin.write("invalid\n")
        assert not ask("x", "constructor")["ok"]
        for link in ("throw", "broken", "broken", "silent", "late"):
            assert not ask(link)["ok"]
        for link in ("throw", "B", "C", "B", "throw"):
            assert ask(link)["ok"]
        bridge.stdin.close()
        assert bridge.wait(timeout=5) == 0
        events = bridge.stderr.read().splitlines()
        assert events == ["invalid bridge request"] + [
            f"torrent {event} {link}"
            for link in ("broken", "broken", "silent", "late")
            for event in ("added", "destroyed")
        ] + [
            "torrent added throw",
            "torrent added B",
            "torrent added C",
            "torrent destroyed throw",
            "torrent added throw",
            "torrent destroyed C",
            "client destroying",
            "torrent destroyed B",
            "torrent destroyed throw",
            "client destroyed",
        ], "asking for B again made it recent, so C went first"


@needs_node
async def test_crash_fails_outstanding_requests_and_next_call_restarts(engine):
    pending = await asyncio.gather(
        engine.inspect("silent", timeout=10),
        engine.inspect("crash", timeout=10),
        return_exceptions=True,
    )
    assert all(
        isinstance(result, EngineError) and "stopped" in str(result)
        for result in pending
    )
    assert not engine._pending
    assert (await engine.inspect(MAGNET, timeout=10)).name == "Stub"


@needs_node
async def test_restart_when_child_exit_precedes_reader_eof(engine, monkeypatch):
    original = engine._read
    hold = asyncio.Event()

    async def delayed(process, ready):
        await original(process, ready)
        await hold.wait()

    monkeypatch.setattr(engine, "_read", delayed)
    await engine.inspect(MAGNET, timeout=10)
    child = engine._process
    child.kill()
    await child.wait()
    assert (await engine.inspect(MAGNET, timeout=10)).name == "Stub"
    assert engine._process is not child
    hold.set()


@needs_node
async def test_cancelled_start_reaps_both_tasks(monkeypatch):
    engine = WebTorrentEngine("node", STUB)
    entered = asyncio.Event()

    async def blocked(*args):
        entered.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(engine, "_read", blocked)
    monkeypatch.setattr(engine, "_drain", blocked)
    start = asyncio.create_task(engine.inspect(MAGNET, timeout=10))
    await entered.wait()
    tasks = tuple(engine._tasks)
    child = engine._process
    folder = engine._directory
    start.cancel()
    with pytest.raises(asyncio.CancelledError):
        await start
    assert child.returncode is not None and not folder.exists()
    assert len(tasks) == 2 and all(task.cancelled() for task in tasks)


@needs_node
async def test_waiters_share_one_failed_start(tmp_path, logs):
    engine = WebTorrentEngine("node", tmp_path / "missing.mjs")
    errors = await asyncio.gather(
        *(engine.inspect(MAGNET, timeout=10) for _ in range(3)), return_exceptions=True
    )
    assert all(
        isinstance(e, EngineError) and "could not start" in str(e) for e in errors
    )
    assert len(logs.at("ERROR")) == 1
    engine._module = STUB
    try:
        assert (await engine.inspect(MAGNET, timeout=10)).name == "Stub"
    finally:
        await engine.close()


# -- subtitle files that come with a file of the torrent -----------------------------

SUBBED = [
    ("Show/E01.mkv", 700),
    ("Show/E01.en.srt", 5),
    ("Show/E01.ru.srt", 5),
    ("Show/E01.forced.srt", 2),
    ("Show/E01.sup", 9),
    ("Show/E02.mkv", 900),
    ("Show/E02.fr.srt", 5),
    ("Show/poster.jpg", 3),
]


async def test_a_file_is_played_with_the_subtitle_files_named_after_it():
    streams = await torrents(FakeEngine(SUBBED)).streams(
        links.select_one(MAGNET, 0), max_height=720
    )
    assert [(s.name, s.language, s.forced, s.url) for s in streams.subtitles] == [
        ("E01.en.srt", "en", False, "http://127.0.0.1:1/1"),
        ("E01.ru.srt", "ru", False, "http://127.0.0.1:1/2"),
        ("E01.forced.srt", None, True, "http://127.0.0.1:1/3"),
    ]


async def test_another_files_subtitles_are_not_offered():
    streams = await torrents(FakeEngine(SUBBED)).streams(
        links.select_one(MAGNET, 5), max_height=720
    )
    assert [s.name for s in streams.subtitles] == ["E02.fr.srt"]


async def test_a_single_film_takes_every_subtitle_file_including_those_in_subs_folders():
    film = [
        ("Film/Film.mkv", 900),
        ("Film/Subs/2_English.srt", 5),
        ("Film/Subs/3_Russian.srt", 5),
        ("Film/other/notes.srt", 1),
    ]
    streams = await torrents(FakeEngine(film)).streams(
        links.select_one(MAGNET, 0), max_height=720
    )
    assert [(s.name, s.language) for s in streams.subtitles] == [
        ("2_English.srt", "en"),
        ("3_Russian.srt", "ru"),
    ]


async def test_a_subtitle_file_that_cannot_be_reached_is_left_out_not_fatal():
    engine = FakeEngine(SUBBED, missing={2})
    streams = await torrents(engine).streams(
        links.select_one(MAGNET, 0), max_height=720
    )
    assert [s.name for s in streams.subtitles] == ["E01.en.srt", "E01.forced.srt"]
    assert streams.video == "http://127.0.0.1:1/0"


async def test_no_more_subtitle_files_than_the_limit_are_given_addresses(monkeypatch):
    from strawberry_remote.ext.webtorrent import extension as module

    monkeypatch.setattr(module, "SUBTITLE_LIMIT", 2)
    streams = await torrents(FakeEngine(SUBBED)).streams(
        links.select_one(MAGNET, 0), max_height=720
    )
    assert [s.name for s in streams.subtitles] == ["E01.en.srt", "E01.ru.srt"]


@pytest.mark.parametrize(
    ("name", "forced"),
    [
        ("Movie.forced.srt", True),
        ("Movie.Forced.en.srt", True),
        ("Movie_forced_en.srt", True),
        ("Movie-forced.srt", True),
        ("Movie.en.srt", False),
        ("Reinforced.srt", False),
        ("forced.mp4.srt", True),
    ],
)
def test_forced_is_a_word_of_the_name_not_a_part_of_one(name, forced):
    assert is_forced(name) is forced
