"""The PornHub source: reading a results page, and staying behind the adult switch."""

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

import strawberry_remote.ext.pornhub.extension as module
from strawberry_remote.ext.api import ExtensionError
from strawberry_remote.ext.pornhub.results import parse_results, seconds_of
from strawberry_remote.ext.registry import Extensions

from .support.extensions import discovered_one

# What a results page looks like, reduced to what is read from it.
ITEM = """
<li class="pcVideoListItem js-pop videoblock videoBox" data-video-vkey="{key}">
  <a class="fade linkVideoThumb js-linkVideoThumb img" href="/view_video.php?viewkey={key}" title="{title}">
    <img class="thumb" src="placeholder.gif" {picture}="https://img.example/{key}.jpg">
    <var class="duration">{length}</var>
  </a>
  <div class="usernameWrap"><a href="/model/x">{owner}</a></div>
</li>
"""
PAGE = (
    "<html><body><ul>"
    + ITEM.format(
        key="aa11",
        title="First video",
        length="10:24",
        owner="Alice",
        picture="data-image",
    )
    + ITEM.format(
        key="bb22",
        title="Second",
        length="1:02:03",
        owner="",
        picture="data-mediumthumb",
    )
    + '<li class="pcVideoListItem"><a class="linkVideoThumb" title="No key"></a></li>'
    + ITEM.format(key="cc33", title="  ", length="0:10", owner="", picture="data-image")
    + ITEM.format(
        key="dd44", title="Fourth", length="live", owner="Bo", picture="data-src"
    )
    + "</ul></body></html>"
)


@pytest.mark.parametrize(
    ("text", "seconds"),
    [("10:24", 624.0), ("1:02:03", 3723.0), ("0:10", 10.0), ("live", None), ("", None)],
)
def test_a_duration_is_read_as_seconds(text, seconds):
    assert seconds_of(text) == seconds


def test_a_page_gives_its_videos_in_order_and_skips_what_cannot_be_used():
    found = parse_results(PAGE)
    assert [(r.title, r.duration, r.channel) for r in found] == [
        ("First video", 624.0, "Alice"),
        ("Second", 3723.0, None),
        ("Fourth", None, "Bo"),
    ]
    first = found[0]
    assert first.url == "https://www.pornhub.com/view_video.php?viewkey=aa11"
    assert [r.thumbnail for r in found] == [
        "https://img.example/aa11.jpg",
        "https://img.example/bb22.jpg",
        None,
    ]


def test_a_page_with_no_results_gives_none():
    assert parse_results("<html><body>nothing here</body></html>") == []


async def serve(handler):
    app = web.Application()
    app.router.add_get("/search", handler)
    server = TestServer(app)
    await server.start_server()
    return server


async def test_a_search_asks_as_a_visitor_who_confirmed_their_age(monkeypatch):
    seen = {}

    async def handler(request):
        seen["query"] = request.query["search"]
        seen["cookies"] = dict(request.cookies)
        seen["agent"] = request.headers.get("User-Agent")
        return web.Response(text=PAGE, content_type="text/html")

    server = await serve(handler)
    monkeypatch.setattr(module, "SEARCH_URL", str(server.make_url("/search")))
    try:
        extensions = Extensions([discovered_one("pornhub"), discovered_one("yt-dlp")])
        extensions.adult = True
        hits = await extensions.search("pornhub", "two words", limit=2)
    finally:
        await server.close()
    assert [h.title for h in hits] == ["First video", "Second"], "the limit applies"
    assert hits[0].source == "pornhub" and hits[0].thumbnail
    assert seen["query"] == "two words"
    assert seen["cookies"]["age_verified"] == "1" and seen["cookies"]["accessPH"] == "1"
    assert seen["agent"] and "python" not in seen["agent"].lower()


async def test_a_search_the_site_refuses_says_so(monkeypatch):
    async def handler(request):
        return web.Response(status=403)

    server = await serve(handler)
    monkeypatch.setattr(module, "SEARCH_URL", str(server.make_url("/search")))
    try:
        with pytest.raises(ExtensionError, match="403"):
            await module.PornHubExtension().search("x", limit=5)
    finally:
        await server.close()


async def test_a_search_nobody_answers_says_so(monkeypatch):
    monkeypatch.setattr(module, "SEARCH_URL", "http://127.0.0.1:9/search")
    with pytest.raises(ExtensionError, match="could not be read"):
        await module.PornHubExtension().search("x", limit=5)


LINK = "https://www.pornhub.com/view_video.php?viewkey=aa11"


def test_the_source_is_adult_and_owns_its_links_only_when_adult_sources_are_on():
    extensions = Extensions([discovered_one("pornhub")])
    (manifest,) = (s.manifest for s in extensions._slots.values())
    assert manifest.adult
    assert extensions.claim(LINK) is None
    assert extensions.blocked(LINK) == manifest
    assert extensions.searchable() == []
    extensions.adult = True
    assert extensions.claim(LINK) == manifest
    assert extensions.blocked(LINK) is None
    assert extensions.searchable() == [manifest]
    other = "https://www.pornhub.org/model/someone"
    assert extensions.claim(other) == manifest, "its other hosts too"
