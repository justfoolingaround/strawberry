"""The web UI end to end: authentication, validation, browsing, links, artwork."""

from __future__ import annotations

import asyncio
import contextlib
import io
import time

import httpx
import pytest
from PIL import Image
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect
from strawberry_cord_testing.media import make_clip

from strawberry_remote.core.facade import Strawberry
from strawberry_remote.ext.api import (
    Capability,
    ListedVideo,
    Listing,
    MediaInfo,
    SearchHit,
    SourceExtension,
)
from strawberry_remote.ext.registry import Extensions
from strawberry_remote.ext.youtube.innertube import VideoFacts
from strawberry_remote.ext.yt_dlp.engine import ResolveFailed
from strawberry_remote.library.files import MediaFolder
from strawberry_remote.player.controller import Controller
from strawberry_remote.web.app import create_app
from strawberry_remote.web.auth import Authenticator
from strawberry_remote.web.constants import COOKIE_NAME

from .support.extensions import of
from .support.webui import LIGHT, PASSWORD, join, until

pytestmark = pytest.mark.usefixtures("fast_time")


def _listing(count=3, title="Road trip", truncated=False):
    return Listing(
        title=title,
        videos=tuple(
            ListedVideo(url=f"https://www.youtube.com/watch?v=v{n}", title=f"Video {n}")
            for n in range(1, count + 1)
        ),
        truncated=truncated,
    )


async def test_the_api_is_closed_until_a_login_that_sets_a_strict_cookie(fake, library):
    controller = Controller(lambda: Strawberry(fake.token), MediaFolder(library))
    app = create_app(controller, Authenticator(PASSWORD), start_controller=False)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://t") as http:
        health = await http.get("/api/health")
        assert health.status_code == 200 and health.json() == {"ok": True}
        for method, path in [
            ("GET", "/api/state"),
            ("GET", "/api/files"),
            ("POST", "/api/player/skip"),
            ("POST", "/api/queue/clear"),
        ]:
            assert (await http.request(method, path)).status_code == 401, path
        wrong = await http.post("/api/login", json={"password": "nope"})
        assert wrong.status_code == 401
        reply = await http.post("/api/login", json={"password": PASSWORD})
    cookie = reply.headers["set-cookie"].lower()
    assert reply.status_code == 204
    assert (
        COOKIE_NAME in cookie and "httponly" in cookie and "samesite=strict" in cookie
    )


async def test_the_directory_and_info_say_what_can_be_joined_and_chosen(web, fake):
    http, _ = web
    guilds = (await http.get("/api/directory")).json()["guilds"]
    assert guilds[0]["id"] == fake.guild_id
    assert fake.channel_id in [c["id"] for c in guilds[0]["channels"]]
    info = (await http.get("/api/info")).json()
    assert "H264" in info["codecs"] and info["media_browsing"]
    assert (
        info["resolutions"][:2] == ["auto", "1080p"] and "240p" in info["resolutions"]
    )
    assert info["frame_rates"] == ["auto", 60, 30, 15]


async def test_files_are_browsable_and_contained(web):
    http, _ = web
    listing = (await http.get("/api/files")).json()
    assert {e["name"] for e in listing["entries"]} == {"shows", "first.mp4", "long.mp4"}
    assert (await http.get("/api/files", params={"path": "shows"})).json()[
        "parent"
    ] == ""
    assert (await http.get("/api/files", params={"path": "../"})).status_code == 404
    reply = await http.post("/api/queue", json={"file": "../../etc/passwd"})
    assert reply.status_code == 404


async def test_only_http_urls_can_be_queued(web):
    http, _ = web
    for bad in ("file:///etc/passwd", "concat:a|b", "/etc/passwd", "ftp://x/y.mp4"):
        reply = await http.post("/api/queue", json={"url": bad})
        assert reply.status_code == 422, bad
    both = await http.post(
        "/api/queue", json={"url": "https://x/a.mp4", "file": "first.mp4"}
    )
    assert both.status_code == 422
    ok = await http.post("/api/queue", json={"url": "https://example.com/a.mp4"})
    assert ok.status_code == 200 and ok.json()["queue"][0]["kind"] == "url"
    # A link as long as a magnet with fifty trackers (3 KB) is still a link.
    long = "https://example.com/a.mp4?" + "&".join(f"tr={i:04}" * 12 for i in range(50))
    assert 3000 < len(long) < 8192
    assert (await http.post("/api/queue", json={"url": long})).status_code == 200
    too_long = "https://example.com/" + "a" * 8192
    assert (await http.post("/api/queue", json={"url": too_long})).status_code == 422


async def test_queue_editing(web):
    http, controller = web
    for name in ("first.mp4", "shows/second.mp4", "long.mp4"):
        state = (await http.post("/api/queue", json={"file": name})).json()
    ids = [i["id"] for i in state["queue"]]
    assert [i["title"] for i in state["queue"]] == ["first", "second", "long"]
    moved = (await http.post(f"/api/queue/{ids[2]}/move", json={"to": 0})).json()
    assert [i["title"] for i in moved["queue"]] == ["long", "first", "second"]
    removed = (await http.delete(f"/api/queue/{ids[0]}")).json()
    assert [i["title"] for i in removed["queue"]] == ["long", "second"]
    assert (await http.delete("/api/queue/nope")).status_code == 404
    assert (await http.post("/api/queue/clear")).json()["queue"] == []
    assert controller.state().status == "idle"


async def test_settings_are_validated(web):
    http, _ = web
    ok = await http.post("/api/settings", json={"mode": "audio", "codec": "VP8"})
    assert ok.json()["settings"]["mode"] == "audio"
    assert (
        await http.post("/api/settings", json={"codec": "BOGUS"})
    ).status_code == 422
    assert (
        await http.post("/api/settings", json={"mode": "karaoke"})
    ).status_code == 422


async def test_controls_need_something_playing(web):
    http, _ = web
    for path in ("pause", "resume", "skip"):
        assert (await http.post(f"/api/player/{path}")).status_code == 409, path
    assert (
        await http.post("/api/player/seek", json={"position": 3})
    ).status_code == 409
    assert (await http.post("/api/player/play")).status_code == 409


async def test_subscribers_see_state_changes(web, fake):
    http, controller = web
    queue = controller.subscribe()
    first = await asyncio.wait_for(queue.get(), 2)
    assert first["type"] == "state"
    await http.post("/api/queue", json={"file": "first.mp4"})
    messages = [await asyncio.wait_for(queue.get(), 2) for _ in range(2)]
    notice = next(m for m in messages if m["type"] == "notice")
    assert (notice["kind"], notice["title"], notice["message"]) == (
        "queued",
        "Added to the queue",
        "first",
    )
    assert notice["ttl_ms"] > 0 and notice["id"]
    state = next(m for m in messages if m["type"] == "state")
    assert state["state"]["queue"][0]["title"] == "first"


def test_the_websocket_pushes_state_and_requires_a_session(library):
    """Starlette's client drives the socket; no Discord is involved."""

    controller = Controller(lambda: Strawberry("x.y.z"), MediaFolder(library))
    auth = Authenticator(PASSWORD)
    app = create_app(controller, auth, start_controller=False)
    with TestClient(app) as client:
        with pytest.raises(WebSocketDisconnect):
            with client.websocket_connect("/api/ws"):
                pass
        assert client.post("/api/login", json={"password": PASSWORD}).status_code == 204
        with client.websocket_connect("/api/ws") as socket:
            first = socket.receive_json()
            assert first["type"] == "state"
            assert first["state"]["status"] == "idle"
            client.post("/api/queue", json={"url": "https://example.com/v.mp4"})
            update = socket.receive_json()
            while update["type"] != "state":
                update = socket.receive_json()
            assert update["state"]["queue"][0]["kind"] == "url"


async def test_the_source_names_an_untitled_item(web, fake, monkeypatch):
    from dataclasses import replace

    import strawberry_remote.player.prefetch as module

    real = module.open_source

    def titled(target, **kwargs):
        source = real(target, **kwargs)
        source.opened = replace(source.opened, title="What It Is Really Called")
        return source

    monkeypatch.setattr(module, "open_source", titled)
    http, controller = web
    await join(http, fake)
    await http.post("/api/queue", json={"file": "first.mp4"})
    await http.post("/api/queue", json={"file": "long.mp4", "title": "My own name"})
    await until(lambda: controller.state().status == "playing", "playing")
    assert controller.state().current.title == "What It Is Really Called"
    await http.post("/api/player/skip")
    await until(
        lambda: (
            controller.state().current
            and controller.state().current.detail == "long.mp4"
        ),
        "the second item",
    )
    assert controller.state().current.title == "My own name"


async def test_a_refusal_from_the_resolver_is_shown_as_it_was_said(
    web, fake, monkeypatch
):
    import strawberry_remote.ext.yt_dlp.parsing as intake_module
    import strawberry_remote.player.prefetch as module

    def refuse(target, **kwargs):
        raise ResolveFailed("Video unavailable. This video is private")

    monkeypatch.setattr(module, "open_source", refuse)
    monkeypatch.setattr(intake_module, "list_videos", lambda *a, **k: refuse(a))
    http, controller = web
    await join(http, fake)
    queue = controller.subscribe()
    await http.post("/api/queue", json={"url": "https://youtu.be/abc"})
    notice = None
    deadline = asyncio.get_running_loop().time() + 10
    while notice is None and asyncio.get_running_loop().time() < deadline:
        message = await asyncio.wait_for(queue.get(), 5)
        if message["type"] == "notice" and message["level"] == "error":
            notice = message
    assert notice and notice["level"] == "error"
    assert notice["message"].endswith("Video unavailable. This video is private")
    assert "yt-dlp gave" not in notice["message"]


async def test_a_playlist_link_queues_every_video_by_page(web, fake, monkeypatch):
    import strawberry_remote.ext.yt_dlp.parsing as module

    monkeypatch.setattr(module, "list_videos", lambda url, **k: _listing())
    http, controller = web
    queue = controller.subscribe()
    reply = await http.post(
        "/api/queue", json={"url": "https://www.youtube.com/playlist?list=PL1"}
    )
    assert reply.status_code == 200
    items = reply.json()["queue"]
    assert [i["title"] for i in items] == ["Video 1", "Video 2", "Video 3"]
    assert items[0]["detail"] == "https://www.youtube.com/watch?v=v1"
    assert all(e.resolve for e in controller.playlist._entries)
    notice = next(
        m
        for m in [queue.get_nowait() for _ in range(queue.qsize())]
        if m["type"] == "notice"
    )
    assert (notice["kind"], notice["title"], notice["message"], notice["count"]) == (
        "playlist",
        "Added 3 items to the queue",
        "Road trip",
        3,
    )


async def test_a_video_link_inside_a_playlist_is_one_video_unless_asked(
    web, monkeypatch
):
    import strawberry_remote.ext.yt_dlp.parsing as module

    calls = []

    def listing(url, **kwargs):
        calls.append(kwargs)
        return _listing(1, None) if not kwargs.get("playlist", True) else _listing(4)

    monkeypatch.setattr(module, "list_videos", listing)
    http, _ = web
    link = "https://www.youtube.com/watch?v=abc&list=PL1"
    one = (await http.post("/api/queue", json={"url": link})).json()
    assert len(one["queue"]) == 1
    both = (await http.post("/api/queue", json={"url": link, "playlist": True})).json()
    assert len(both["queue"]) == 5


async def test_a_single_link_is_queued_at_once_and_named_when_known(web, monkeypatch):
    import strawberry_remote.ext.yt_dlp.parsing as module

    def slowly(url, **kwargs):
        time.sleep(1.5)
        return Listing(
            title=None, videos=(ListedVideo(url=url, title="The Real Name"),)
        )

    monkeypatch.setattr(module, "list_videos", slowly)
    http, controller = web
    started = time.monotonic()
    reply = await http.post("/api/queue", json={"url": "https://youtu.be/abc"})
    assert time.monotonic() - started < 1.0, "the request does not wait for yt-dlp"
    assert reply.json()["queue"][0]["title"] == "abc", "queued under its address"
    await until(
        lambda: controller.state().queue[0].title == "The Real Name",
        "the name to be found",
        timeout=6,
    )
    # A lookup still running when the server stops is abandoned, not awaited.
    started = time.monotonic()
    await http.post("/api/queue", json={"url": "https://youtu.be/def"})
    assert time.monotonic() - started < 1.0


async def test_youtube_links_are_named_and_listed_by_the_quick_route(web, monkeypatch):
    import strawberry_remote.ext.yt_dlp.parsing as module

    class Quick:
        def __init__(self, session):
            pass

        async def video(self, video_id):
            assert video_id == "keB27GK61cQ"
            return VideoFacts(title="The Quick Name", duration=14399.0)

        async def playlist(self, playlist_id, *, limit=0):
            assert playlist_id == "PLabc"
            return Listing(
                title="Quick list",
                videos=tuple(
                    ListedVideo(url=f"https://youtu.be/{n:011d}", title=f"v{n}")
                    for n in range(3)
                ),
            )

    import strawberry_remote.ext.youtube.extension as youtube

    monkeypatch.setattr(youtube, "InnerTube", Quick)
    monkeypatch.setattr(
        module, "list_videos", lambda *a, **k: pytest.fail("yt-dlp was not needed")
    )
    http, _ = web
    reply = await http.post("/api/queue", json={"url": "https://youtu.be/keB27GK61cQ"})
    queued = reply.json()["queue"][0]
    assert (queued["title"], queued["duration"]) == ("The Quick Name", 14399.0)
    reply = await http.post(
        "/api/queue",
        json={"url": "https://www.youtube.com/playlist?list=PLabc", "playlist": True},
    )
    assert [q["title"] for q in reply.json()["queue"][1:]] == ["v0", "v1", "v2"]


async def test_an_unreadable_playlist_is_refused_with_the_reason(web, monkeypatch):
    import strawberry_remote.ext.yt_dlp.parsing as module

    def refuse(*a, **k):
        raise ResolveFailed("The playlist does not exist.")

    monkeypatch.setattr(module, "list_videos", refuse)
    http, _ = web
    reply = await http.post(
        "/api/queue", json={"url": "https://www.youtube.com/playlist?list=PL1"}
    )
    assert reply.status_code == 422
    assert "does not exist" in reply.text


async def test_the_stream_is_watched_and_pictured_from_the_browser(
    web, fake, monkeypatch
):
    from strawberry_remote.screens import artwork as artwork_module

    monkeypatch.setattr(artwork_module, "KEEP_DECODING_SECONDS", 0.3)
    http, controller = web
    assert (await http.get("/api/preview.mjpg")).status_code == 409
    assert (await http.get("/api/artwork.jpg")).status_code == 204
    await join(http, fake)
    assert (await http.get("/api/artwork.jpg")).status_code == 204
    await http.post("/api/queue", json={"file": "long.mp4"})
    await until(lambda: controller.state().position > 1.0, "frames to flow")

    picture = None
    for _ in range(80):
        reply = await http.get("/api/artwork.jpg")
        if reply.status_code == 200:
            assert reply.headers["content-type"] == "image/jpeg"
            assert reply.headers["cache-control"] == "no-store"
            picture = reply.content
            break
        await asyncio.sleep(0.1)
    assert picture is not None and picture[:2] == b"\xff\xd8"
    preview = controller._stages.stage.playback.preview
    assert preview.wanted
    await until(lambda: not preview.wanted, "the listener to be let go", timeout=5)

    assert controller.state().preview
    async for jpeg in controller.watch():
        assert jpeg[:2] == b"\xff\xd8"
        break


async def test_audio_only_artwork_comes_from_the_file_itself(web, fake):
    http, controller = web
    await http.post("/api/settings", json={"mode": "audio"})
    await join(http, fake)
    await http.post("/api/queue", json={"file": "long.mp4"})
    await until(lambda: controller.state().status == "playing", "playing")
    reply = await http.get("/api/artwork.jpg")
    assert reply.status_code == 200 and reply.content[:2] == b"\xff\xd8"


def test_a_still_from_a_file_is_a_jpeg_at_the_width_asked(tmp_path):
    from strawberry_remote.library.still import still

    clip = make_clip(tmp_path / "c.mp4", seconds=2.0, width=640, height=360)
    picture = still(str(clip), at=1.0, width=320)
    assert picture is not None
    image = Image.open(io.BytesIO(picture))
    assert image.format == "JPEG" and image.size == (320, 180)
    assert still(str(tmp_path / "missing.mp4")) is None


async def test_it_works_behind_a_proxy_whether_or_not_the_prefix_is_stripped():
    controller = Controller(lambda: Strawberry("unused"))
    app = create_app(
        controller,
        Authenticator(PASSWORD),
        base_path="/strawberry",
        start_controller=False,
    )
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://proxy") as http:
        for sent in ("/strawberry/api/health", "/api/health"):
            assert (await http.get(sent)).status_code == 200, sent
        login = await http.post("/strawberry/api/login", json={"password": PASSWORD})
        assert login.status_code == 204
        assert "Path=/strawberry" in login.headers["set-cookie"], "scoped to the prefix"
        bare = await http.get("/strawberry")
        assert bare.status_code == 308, "to the folder the page is relative to"
        assert bare.headers["location"].endswith("/strawberry/")


async def test_search_needs_a_login_and_lists_what_the_extension_found(
    web, fake, library, monkeypatch
):
    from strawberry_remote.ext.yt_dlp import engine as yt_dlp

    asked = []

    def extract(url, options):
        asked.append(url)
        return {
            "entries": [
                {"id": "a", "url": "https://www.youtube.com/watch?v=a", "title": "A"}
            ]
        }

    monkeypatch.setattr(yt_dlp, "extract", extract)
    http, _ = web
    reply = await http.get("/api/search", params={"q": "cats", "limit": 3})
    assert reply.status_code == 200
    assert reply.json() == [
        {
            "source": "youtube",
            "url": "https://www.youtube.com/watch?v=a",
            "title": "A",
            "channel": None,
            "duration": None,
            "live": False,
            "playable": True,
            "thumbnail": None,
            "detail": None,
            "adult": False,
        }
    ]
    assert asked == ["ytsearch3:cats"]
    sources = (await http.get("/api/info")).json()["search"]
    assert [(s["id"], s["label"], s["hint"]) for s in sources] == [
        ("youtube", "YouTube", "Search YouTube"),
        ("twitch", "Twitch", "Search Twitch channels"),
    ]
    for source in sources:
        assert source["icon"]["viewbox"] == "0 -960 960 960"
        assert source["icon"]["path"].startswith("m")

    found = {e["id"]: e for e in (await http.get("/api/extensions")).json()}
    assert found["yt-dlp"]["kind"] == "dependency"
    assert found["yt-dlp"]["state"] == "ready", "YouTube's search needed it"
    assert found["twitch"]["state"] == "dormant", "nothing has asked Twitch yet"
    assert found["youtube"]["requires"] == ["yt-dlp"]
    assert "search" in found["twitch"]["offers"] and found["twitch"]["problem"] is None
    assert found["twitch"]["capabilities"] & 8, "search is bit 3 of the flags"
    assert (await http.get("/api/search")).status_code == 422
    assert (await http.get("/api/search", params={"q": "x" * 201})).status_code == 422
    assert (
        await http.get("/api/search", params={"q": "x", "limit": 26})
    ).status_code == 422
    assert (
        await http.get("/api/search", params={"q": "x", "source": "vimeo"})
    ).status_code == 404

    transport = httpx.ASGITransport(
        app=create_app(
            Controller(lambda: Strawberry(fake.token), MediaFolder(library)),
            Authenticator(PASSWORD),
            start_controller=False,
        )
    )
    async with httpx.AsyncClient(transport=transport, base_url="http://t") as anon:
        assert (await anon.get("/api/search", params={"q": "x"})).status_code == 401


# -- links that hold several things: look first, then choose ---------------------


class Crate(SourceExtension):
    """A source that is not YouTube: one link holds three files, each a link of its own."""

    def multiple(self, url):
        return "#" not in url

    async def listing(self, url, *, limit):
        return Listing(
            title="The crate",
            videos=tuple(
                ListedVideo(url=f"{url}#{n}", title=f"Track {n}", duration=60.0 * n)
                for n in range(1, 4)
            ),
            truncated="long" in url,
        )


@contextlib.asynccontextmanager
async def _serving(fake, library, extensions):
    controller = Controller(
        lambda: Strawberry(fake.token), MediaFolder(library), extensions=extensions
    )
    controller.settings = LIGHT.model_copy()
    app = create_app(controller, Authenticator(PASSWORD), start_controller=False)
    await controller.start()
    await controller.wait_ready(10)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://t") as http:
        assert (
            await http.post("/api/login", json={"password": PASSWORD})
        ).status_code == 204
        yield http, controller
    await controller.close()


@pytest.fixture
async def crate_web(fake, library):
    crate = of(
        Crate(),
        "crate",
        hosts=(),
        schemes=("crate",),
        capabilities=Capability.LISTING,
    )
    async with _serving(fake, library, Extensions([crate])) as served:
        yield served


class Peekable(SourceExtension):
    async def peek(self, url):
        return MediaInfo(title="A Video", channel="Pyrocynical", duration=60.0)


async def test_a_link_names_its_channel_once_the_source_has_looked(fake, library):
    peekable = of(Peekable(), "peekable", hosts=(), schemes=("peek",))
    async with _serving(fake, library, Extensions([peekable])) as (http, controller):
        await http.post("/api/queue", json={"url": "peek://v"})
        await until(lambda: controller.playlist.items()[0].channel, "the channel")
        (item,) = controller.playlist.items()
    assert (item.title, item.channel, item.site) == (
        "A Video",
        "Pyrocynical",
        "Peekable",
    )


async def test_a_link_that_holds_several_things_is_looked_into_before_anything_is_queued(
    crate_web,
):
    http, controller = crate_web
    reply = await http.get("/api/listing", params={"url": "crate://shelf"})
    assert reply.status_code == 200
    body = reply.json()
    assert body["multiple"] is True and body["title"] == "The crate"
    assert [(e["url"], e["title"], e["duration"]) for e in body["entries"]] == [
        ("crate://shelf#1", "Track 1", 60.0),
        ("crate://shelf#2", "Track 2", 120.0),
        ("crate://shelf#3", "Track 3", 180.0),
    ]
    assert len(controller.playlist) == 0, "looking queues nothing"


async def test_a_link_that_is_one_thing_says_so_without_listing_it(crate_web):
    http, _ = crate_web
    body = (await http.get("/api/listing", params={"url": "crate://shelf#2"})).json()
    assert body == {"multiple": False, "title": None, "entries": [], "truncated": False}


async def test_the_picked_entries_are_queued_in_order_with_their_lengths(crate_web):
    http, controller = crate_web
    picked = [
        {"url": "crate://shelf#3", "title": "Track 3", "duration": 180.0},
        {"url": "crate://shelf#1", "title": "Track 1", "duration": 60.0},
    ]
    queue = controller.subscribe()
    reply = await http.post(
        "/api/queue/many", json={"items": picked, "title": "The crate"}
    )
    assert reply.status_code == 200
    items = reply.json()["queue"]
    assert [(i["title"], i["duration"]) for i in items] == [
        ("Track 3", 180.0),
        ("Track 1", 60.0),
    ]
    assert all(e.resolve and e.titled for e in controller.playlist._entries)
    notice = next(
        m
        for m in [queue.get_nowait() for _ in range(queue.qsize())]
        if m["type"] == "notice"
    )
    assert (notice["title"], notice["message"], notice["count"]) == (
        "Added 2 items to the queue",
        "The crate",
        2,
    )


async def test_picked_entries_may_go_to_the_front_and_must_be_links_someone_plays(
    crate_web,
):
    http, controller = crate_web
    await http.post("/api/queue", json={"url": "crate://shelf#1", "title": "Already"})
    await http.post(
        "/api/queue/many",
        json={
            "items": [{"url": "crate://shelf#2", "title": "Next"}],
            "play_next": True,
        },
    )
    assert [e.item.title for e in controller.playlist._entries] == ["Next", "Already"]
    refused = await http.post(
        "/api/queue/many", json={"items": [{"url": "ftp://nowhere/x"}]}
    )
    assert refused.status_code == 422
    assert len(controller.playlist) == 2, "nothing was queued from a refused pick"
    assert (await http.post("/api/queue/many", json={"items": []})).status_code == 422
    assert (await http.get("/api/listing", params={"url": ""})).status_code == 422


async def test_a_listing_cut_short_says_so(crate_web):
    http, _ = crate_web
    cut = (await http.get("/api/listing", params={"url": "crate://long-shelf"})).json()
    whole = (await http.get("/api/listing", params={"url": "crate://shelf"})).json()
    assert cut["truncated"] is True and whole["truncated"] is False


async def test_a_length_the_listing_did_not_know_does_not_erase_the_one_the_entry_has(
    crate_web,
):
    _, controller = crate_web
    entry = controller._intake.link("crate://shelf#1", "Track 1")
    known = entry.model_copy(
        update={"item": entry.item.model_copy(update={"duration": 7.0})}
    )
    assert controller._intake.with_duration(known, None).item.duration == 7.0
    assert controller._intake.with_duration(known, 9.0).item.duration == 9.0


async def test_a_link_says_which_site_it_is_from(crate_web):
    http, controller = crate_web
    await http.post("/api/queue", json={"url": "crate://shelf#1"})
    await http.post("/api/queue", json={"url": "https://example.com/v.mp4"})
    claimed, unclaimed = [i.model_dump() for i in controller.playlist.items()]
    assert claimed["site"] == "Crate"
    assert unclaimed["site"] is None, (
        "nothing claims it: the screen falls back to its host"
    )


class Shop(SourceExtension):
    async def search(self, query, *, limit):
        return [SearchHit(source="shop", url="shop://item", title=f"{query} item")]

    async def peek(self, url):
        return MediaInfo(title="Shop item")


@pytest.fixture
async def shop_web(fake, library):
    shop = of(
        Shop(),
        "shop",
        hosts=(),
        schemes=("shop",),
        adult=True,
        capabilities=Capability.SEARCH | Capability.PEEK,
    )
    async with _serving(fake, library, Extensions([shop])) as served:
        yield served


async def test_an_adult_source_is_hidden_and_its_links_refused_until_turned_on(
    shop_web,
):
    http, controller = shop_web
    assert (await http.get("/api/info")).json()["search"] == []
    refused = await http.post("/api/queue", json={"url": "shop://item"})
    assert refused.status_code == 403 and "adult" in refused.json()["detail"]
    assert len(controller.playlist) == 0
    assert controller.extensions.claim("shop://item") is None
    assert await controller.extensions.peek("shop://item") is None, "never even asked"
    found = await http.get("/api/search", params={"q": "x", "source": "shop"})
    assert found.status_code == 404, "it cannot even be searched"

    await http.post("/api/settings", json={"adult": "blur"})
    sources = (await http.get("/api/info")).json()["search"]
    assert [(s["id"], s["adult"]) for s in sources] == [("shop", True)]
    hits = (await http.get("/api/search", params={"q": "x", "source": "shop"})).json()
    assert [(h["title"], h["adult"]) for h in hits] == [("x item", True)]
    assert (await controller.extensions.peek("shop://item")).title == "Shop item"
    ok = await http.post("/api/queue", json={"url": "shop://item"})
    assert ok.status_code == 200
    assert controller.playlist.items()[0].adult is True

    await http.post("/api/settings", json={"adult": "off"})
    assert (await http.get("/api/info")).json()["search"] == []
    again = await http.post("/api/queue", json={"url": "shop://item"})
    assert again.status_code == 403


async def test_an_adult_item_is_known_as_one_however_it_reached_the_queue(shop_web):
    """The bug this catches: items from a listing and items restored from a saved
    session lost being from an adult source, so screens showed them unblurred."""
    from strawberry_remote.ext.api import ListedVideo, Listing
    from strawberry_remote.resume.records import SavedItem

    http, controller = shop_web
    await http.post("/api/settings", json={"adult": "blur"})
    listing = Listing(
        title="Shelf", videos=(ListedVideo(url="shop://item", title="Listed"),)
    )
    (listed,) = controller._intake.entries_of(listing)
    assert listed.item.adult and listed.item.site is not None
    saved = SavedItem(
        item_id="q1",
        title="Saved",
        kind="url",
        detail="shop://item",
        target="shop://item",
        resolve=True,
        titled=True,
    )
    restored = controller._restored(saved)
    assert restored is not None and restored.item.adult
    await http.post("/api/settings", json={"adult": "off"})
    assert controller._restored(saved) is None, "adult sources are off: left out"


class Gallery(SourceExtension):
    def __init__(self, thumbnail: str) -> None:
        self._thumbnail = thumbnail

    async def search(self, query, *, limit):
        return [
            SearchHit(
                source="gallery",
                url="gallery://item",
                title=query,
                thumbnail=self._thumbnail,
            ),
            SearchHit(
                source="gallery",
                url="gallery://plain",
                title="plain",
                thumbnail="https://elsewhere.example/p.jpg",
            ),
        ]


async def test_a_thumbnail_that_needs_a_referer_is_fetched_by_the_server(fake, library):
    from aiohttp import web
    from aiohttp.test_utils import unused_port

    async def picture(request):
        if request.headers.get("Referer") != "https://gallery.example/":
            return web.Response(status=403)
        return web.Response(body=b"\xff\xd8jpeg", content_type="image/jpeg")

    app = web.Application()
    _ = app.router.add_get("/t.jpg", picture)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    port = unused_port()
    await web.TCPSite(runner, "127.0.0.1", port).start()
    thumb = f"http://127.0.0.1:{port}/t.jpg"
    gallery = of(
        Gallery(thumb),
        "gallery",
        hosts=(),
        schemes=("gallery",),
        pictures=("127.0.0.1",),
        referer="https://gallery.example/",
        capabilities=Capability.SEARCH,
    )
    try:
        async with _serving(fake, library, Extensions([gallery])) as (http, _):
            hits = (
                await http.get("/api/search", params={"q": "x", "source": "gallery"})
            ).json()
            assert hits[0]["thumbnail"].startswith("api/picture?url="), (
                "the browser is sent to the server, which has the referer"
            )
            assert hits[1]["thumbnail"] == "https://elsewhere.example/p.jpg"
            got = await http.get("/" + hits[0]["thumbnail"])
            assert (got.status_code, got.headers["content-type"]) == (
                200,
                "image/jpeg",
            )
            assert got.content == b"\xff\xd8jpeg"
            elsewhere = await http.get(
                "/api/picture", params={"url": "https://elsewhere.example/p.jpg"}
            )
            assert elsewhere.status_code == 404, "only a source's own hosts are fetched"
    finally:
        await runner.cleanup()
