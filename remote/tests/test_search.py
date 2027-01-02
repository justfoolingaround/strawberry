"""Searching: what is read from yt-dlp's answer, and how the app asks extensions."""

import asyncio

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from strawberry_remote.errors import CommandError
from strawberry_remote.ext.api import ExtensionError, SearchHit, SourceExtension
from strawberry_remote.ext.registry import Extensions, load_extensions
from strawberry_remote.ext.youtube.extension import WATCH_URL
from strawberry_remote.ext.yt_dlp import engine as yt_dlp_module
from strawberry_remote.ext.yt_dlp.engine import ResolveFailed
from strawberry_remote.ext.yt_dlp.extension import YtDlp
from strawberry_remote.ext.yt_dlp.parsing import Found
from strawberry_remote.search import service
from strawberry_remote.search.service import Search

from .support.extensions import of

SEARCH_KEY = "ytsearch"


def entry(**fields):
    return {
        "id": "abc",
        "url": "https://www.youtube.com/watch?v=abc",
        "title": "A video",
        **fields,
    }


def found(query="x", limit=3):
    return YtDlp().search(SEARCH_KEY, query, limit=limit, watch_url=WATCH_URL)


@pytest.fixture
def answers(monkeypatch):
    """What yt-dlp is made to answer, and what it was asked."""
    asked: list[tuple[str, dict]] = []
    reply: dict = {"entries": []}

    def extract(url, options):
        asked.append((url, dict(options)))
        return reply

    monkeypatch.setattr(yt_dlp_module, "extract", extract)
    return asked, reply


def test_the_search_is_yt_dlps_own_and_flat(answers):
    asked, reply = answers
    reply["entries"] = [entry()]
    found("lofi beats", limit=5)
    url, options = asked[0]
    assert url == "ytsearch5:lofi beats"
    assert options["extract_flat"] is True and options["playlistend"] == 5


def test_a_result_carries_what_a_row_shows(answers):
    _, reply = answers
    reply["entries"] = [
        entry(
            channel="Lofi Girl",
            uploader="someone else",
            duration=215.0,
            live_status="not_live",
            thumbnails=[{"url": "https://i/small.jpg", "width": 120}],
        )
    ]
    assert found() == [
        Found(
            url="https://www.youtube.com/watch?v=abc",
            title="A video",
            channel="Lofi Girl",
            duration=215.0,
            live=False,
            thumbnail="https://i/small.jpg",
        )
    ]


@pytest.mark.parametrize("status", ["is_live", "is_upcoming"])
def test_a_live_or_upcoming_stream_is_marked_live(answers, status):
    _, reply = answers
    reply["entries"] = [entry(live_status=status)]
    assert found()[0].live is True


def test_the_uploader_names_the_channel_when_there_is_no_channel(answers):
    _, reply = answers
    reply["entries"] = [entry(uploader="Uploader")]
    assert found()[0].channel == "Uploader"


def test_the_watch_page_is_built_from_the_id_when_there_is_no_url(answers):
    _, reply = answers
    reply["entries"] = [{"id": "xyz", "title": "No url"}]
    assert found()[0].url == "https://www.youtube.com/watch?v=xyz"


def test_the_smallest_sharp_thumbnail_is_chosen_else_the_largest(answers):
    _, reply = answers
    pictures = [
        {"url": "https://i/120", "width": 120},
        {"url": "https://i/480", "width": 480},
        {"url": "https://i/320", "width": 320},
    ]
    reply["entries"] = [
        entry(thumbnails=pictures),
        entry(id="b", url="https://www.youtube.com/watch?v=b", thumbnails=pictures[:1]),
    ]
    sharp, only_small = found()
    assert sharp.thumbnail == "https://i/320"
    assert only_small.thumbnail == "https://i/120"


def test_what_cannot_be_listed_is_left_out_not_failed_on(answers):
    _, reply = answers
    reply["entries"] = [
        None,
        "not an entry",
        entry(title=None),
        entry(url="http://insecure.example/v"),
        {"title": "no id and no url"},
        entry(id="ok", url="https://www.youtube.com/watch?v=ok", title="Kept"),
    ]
    assert [h.title for h in found(limit=9)] == ["Kept"]


def test_no_more_than_the_limit_come_back(answers):
    _, reply = answers
    reply["entries"] = [
        entry(id=str(n), url=f"https://www.youtube.com/watch?v={n}") for n in range(6)
    ]
    assert len(found(limit=4)) == 4


@pytest.mark.parametrize("answer", [{}, {"entries": "many"}, {"entries": None}])
def test_an_answer_without_a_list_finds_nothing(answers, answer):
    _, reply = answers
    reply.clear()
    reply.update(answer)
    assert found() == []


@pytest.mark.parametrize("answer", [None, "text", 3])
def test_an_answer_that_is_not_even_a_table_is_a_failure(monkeypatch, answer):
    monkeypatch.setattr(yt_dlp_module, "extract", lambda url, options: answer)
    with pytest.raises(ExtensionError):
        found()


def test_yt_dlp_refusing_is_an_extension_error_with_its_reason(monkeypatch):
    def refuse(url, options):
        raise ResolveFailed("HTTP Error 429")

    monkeypatch.setattr(yt_dlp_module, "extract", refuse)
    with pytest.raises(ExtensionError, match="429"):
        found()


async def test_the_youtube_extension_turns_results_into_hits(answers):
    _, reply = answers
    reply["entries"] = [entry(channel="C", duration=9.0, live_status="is_live")]
    extensions = load_extensions()
    hits = await extensions.search("youtube", "x", limit=3)
    assert hits == [
        SearchHit(
            source="youtube",
            url="https://www.youtube.com/watch?v=abc",
            title="A video",
            channel="C",
            duration=9.0,
            live=True,
        )
    ]


class Shelf(SourceExtension):
    """A source nobody wrote into the app: the way a new one is added."""

    def __init__(self, hits=(), fail=None):
        self.hits = list(hits)
        self.fail = fail
        self.asked: list[tuple[str, int]] = []

    async def search(self, query, *, limit):
        self.asked.append((query, limit))
        if self.fail:
            raise ExtensionError(self.fail)
        return self.hits


def hit(title="A"):
    return SearchHit(source="shelf", url=f"https://shelf.example/{title}", title=title)


def shelf_of(shelf):
    return of(shelf, "shelf", name="Shelf", hint="Search the shelf")


def search_over(*found):
    return Search(Extensions(found))


def test_the_default_search_offers_youtube_then_twitch():
    sources = Search().sources()
    assert [(s.id, s.label, s.hint) for s in sources] == [
        ("youtube", "YouTube", "Search YouTube"),
        ("twitch", "Twitch", "Search Twitch channels"),
    ]
    assert all(s.icon is not None for s in sources)


async def test_a_source_is_searched_by_id_and_the_query_is_trimmed():
    shelf = Shelf([hit()])
    assert await search_over(shelf_of(shelf)).find("shelf", "  tin  ", 5) == [hit()]
    assert shelf.asked == [("tin", 5)]


async def test_an_extension_that_cannot_search_is_not_offered():
    class Quiet(SourceExtension):
        pass

    search = search_over(of(Quiet(), "quiet", name="Quiet"), shelf_of(Shelf()))
    assert [s.id for s in search.sources()] == ["shelf"]
    with pytest.raises(CommandError) as caught:
        await search.find("quiet", "x")
    assert caught.value.status == 404


async def test_an_unknown_source_is_not_found_and_a_blank_query_is_refused():
    search = search_over(shelf_of(Shelf()))
    with pytest.raises(CommandError) as unknown:
        await search.find("vimeo", "x")
    assert unknown.value.status == 404
    with pytest.raises(CommandError) as blank:
        await search.find("shelf", "   ")
    assert blank.value.status == 422


async def test_the_limit_is_kept_within_bounds():
    shelf = Shelf()
    search = search_over(shelf_of(shelf))
    await search.find("shelf", "cats", 999)
    await search.find("shelf", "dogs", 0)
    assert [limit for _, limit in shelf.asked] == [25, 1]


async def test_a_source_failing_is_a_bad_gateway_with_its_reason():
    search = search_over(shelf_of(Shelf(fail="HTTP Error 429")))
    with pytest.raises(CommandError) as caught:
        await search.find("shelf", "x")
    assert caught.value.status == 502
    assert "Shelf" in str(caught.value) and "429" in str(caught.value)


PICTURE = bytes(range(256)) * 200
"""A thumbnail's bytes: enough that a host sends them in pieces."""


async def picture_host(pieces: int = 3, *, kind: str = "image/jpeg", status: int = 200):
    """A thumbnail host that sends a picture in pieces, pausing between them, and
    remembers the referers it was sent."""
    asked: list[str | None] = []

    async def serve(request: web.Request) -> web.StreamResponse:
        asked.append(request.headers.get("Referer"))
        reply = web.StreamResponse(status=status, headers={"Content-Type": kind})
        await reply.prepare(request)
        step = len(PICTURE) // pieces + 1
        for start in range(0, len(PICTURE), step):
            await reply.write(PICTURE[start : start + step])
            await asyncio.sleep(0.05)
        await reply.write_eof()
        return reply

    app = web.Application()
    _ = app.router.add_get("/thumb.jpg", serve)
    server = TestServer(app, host="127.0.0.1")
    await server.start_server()
    return server, asked


def pictured_search():
    return search_over(
        of(Shelf(), "shelf", pictures=["127.0.0.1"], referer="https://shelf.example/")
    )


async def test_a_picture_from_a_slow_host_is_passed_on_whole_with_its_referer():
    server, asked = await picture_host()
    try:
        body, kind = await pictured_search().picture(str(server.make_url("/thumb.jpg")))
    finally:
        await server.close()
    assert (len(body), kind) == (len(PICTURE), "image/jpeg")
    assert body == PICTURE
    assert asked == ["https://shelf.example/"]


@pytest.mark.parametrize(("kind", "status"), [("text/html", 200), ("image/jpeg", 404)])
async def test_what_is_not_a_picture_is_refused(kind, status):
    server, _ = await picture_host(kind=kind, status=status)
    try:
        with pytest.raises(CommandError) as refused:
            _ = await pictured_search().picture(str(server.make_url("/thumb.jpg")))
    finally:
        await server.close()
    assert refused.value.status == 502


async def test_a_picture_too_big_is_refused(monkeypatch):
    monkeypatch.setattr(service, "PICTURE_BYTES", len(PICTURE) - 1)
    server, _ = await picture_host()
    try:
        with pytest.raises(CommandError):
            _ = await pictured_search().picture(str(server.make_url("/thumb.jpg")))
    finally:
        await server.close()


async def test_only_a_sources_picture_hosts_are_fetched():
    with pytest.raises(CommandError) as refused:
        _ = await pictured_search().picture("https://elsewhere.example/a.jpg")
    assert refused.value.status == 404
