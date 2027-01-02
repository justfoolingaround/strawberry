"""The stream proxy: what the player is handed, and what the real server is asked."""

from __future__ import annotations

import asyncio
import logging
import time
import urllib.error
import urllib.request
from collections.abc import AsyncIterator

import m3u8
import pytest
from aiohttp import web
from aiohttp.test_utils import unused_port

from strawberry_remote.ext.api import Streams
from strawberry_remote.ext.streamproxy.playlist import Numbering, SegmentFilter, rewrite
from strawberry_remote.ext.streamproxy.service import StreamProxy
from strawberry_remote.ext.streamproxy.settings import ProxySettings
from strawberry_remote.ext.twitch.ads import TwitchAds

BASE = "https://cdn.example/live/index.m3u8"


def local(address: str, suffix: str) -> str:
    return f"L<{address}>{suffix}"


class DropFirst(SegmentFilter):
    def unwanted(self, playlist: m3u8.M3U8) -> frozenset[int]:
        return frozenset({0})


MEDIA = """#EXTM3U
#EXT-X-TARGETDURATION:2
#EXT-X-MEDIA-SEQUENCE:50
#EXTINF:2,
seg-a
#EXTINF:2,
seg-b.ts
"""


def test_every_address_of_a_playlist_points_at_the_local_server():
    done = rewrite(MEDIA, BASE, local)
    assert "L<https://cdn.example/live/seg-a>.ts" in done.text, (
        "an address with no extension still needs one or ffmpeg refuses it"
    )
    assert "L<https://cdn.example/live/seg-b.ts>.ts" in done.text
    assert (done.kept, done.dropped) == (2, 0)


def test_a_variant_playlist_names_local_playlists_and_keys():
    text = (
        "#EXTM3U\n"
        '#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="a",NAME="en",URI="audio/index"\n'
        '#EXT-X-STREAM-INF:BANDWIDTH=1,AUDIO="a"\nvideo/index\n'
    )
    done = rewrite(text, BASE, local)
    assert "L<https://cdn.example/live/audio/index>.m3u8" in done.text
    assert "L<https://cdn.example/live/video/index>.m3u8" in done.text


def test_a_source_can_cut_segments_and_the_cut_is_marked_as_a_splice():
    done = rewrite(MEDIA, BASE, local, segments=DropFirst())
    assert (done.kept, done.dropped) == (1, 1)
    assert "seg-a" not in done.text
    assert "#EXT-X-DISCONTINUITY" in done.text, "the player must expect a jump"


def test_a_playlist_is_not_cut_when_asked_to_keep_everything():
    done = rewrite(MEDIA, BASE, local, segments=DropFirst(), keep_all=True)
    assert (done.kept, done.dropped) == (2, 0)


def test_a_live_playlist_keeps_one_unbroken_numbering_across_cuts():
    numbering = Numbering()
    first = rewrite(MEDIA, BASE, local, numbering, segments=DropFirst())
    later = rewrite(
        MEDIA.replace("seg-a", "seg-c").replace("seg-b.ts", "seg-d.ts"),
        BASE,
        local,
        numbering,
        segments=DropFirst(),
    )
    assert "MEDIA-SEQUENCE" not in first.text, "the first kept segment is number 0"
    assert "#EXT-X-MEDIA-SEQUENCE:1" in later.text, (
        "the player sees new segments arrive, never the numbers jump back"
    )


TWITCH = """#EXTM3U
#EXT-X-TARGETDURATION:2
#EXT-X-DATERANGE:ID="stitched-ad-1",CLASS="twitch-stitched-ad",START-DATE="2026-12-20T07:17:23.717Z",DURATION=4.0
#EXT-X-PROGRAM-DATE-TIME:2026-12-20T07:17:23.717Z
#EXTINF:2,
ad1.ts
#EXTINF:2,
ad2.ts
#EXTINF:2,
live1.ts
#EXTINF:2,Amazon
promo.ts
#EXTINF:2,
live2.ts
"""


def test_twitch_ads_are_found_by_their_date_range_and_by_their_title():
    playlist = m3u8.loads(TWITCH)
    gone = TwitchAds().unwanted(playlist)
    names = [playlist.segments[i].uri for i in sorted(gone)]
    assert names == ["ad1.ts", "ad2.ts", "promo.ts"]


def test_a_segment_after_the_ad_window_is_not_an_ad():
    playlist = m3u8.loads(TWITCH)
    assert 2 not in TwitchAds().unwanted(playlist)


class Upstream:
    """A server that records what it was asked and answers like a picky CDN."""

    def __init__(self) -> None:
        self.asked: list[tuple[str, dict[str, str]]] = []
        self.runner: web.AppRunner | None = None
        self.port = 0

    async def handle(self, request: web.Request) -> web.StreamResponse:
        self.asked.append((request.raw_path, dict(request.headers)))
        if request.headers.get("Referer") != "https://site.example/":
            return web.Response(status=412)
        if request.path.endswith("index.m3u8"):
            body = f"#EXTM3U\n#EXT-X-TARGETDURATION:2\n#EXTINF:2,\nhttp://127.0.0.1:{self.port}/a%2Fb/seg%7E1\n"
            return web.Response(text=body)
        return web.Response(body=b"\x47" + b"x" * 999, content_type="video/mp2t")


@pytest.fixture
async def upstream() -> AsyncIterator[Upstream]:
    found = Upstream()
    app = web.Application()
    _ = app.router.add_get("/{tail:.*}", found.handle)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    found.port = unused_port()
    await web.TCPSite(runner, "127.0.0.1", found.port).start()
    yield found
    await runner.cleanup()


def fetch(address: str, headers: dict[str, str] | None = None) -> tuple[int, bytes]:
    asking = urllib.request.Request(address, headers=headers or {})
    try:
        with urllib.request.urlopen(asking, timeout=20) as reply:
            return reply.status, reply.read()
    except urllib.error.HTTPError as exc:
        return exc.code, b""


async def test_the_player_is_served_the_stream_with_the_headers_the_source_asked_for(
    upstream: Upstream,
):
    proxy = StreamProxy()
    try:
        wrapped = proxy.wrap(
            Streams(
                video=f"http://127.0.0.1:{upstream.port}/live/index.m3u8",
                headers={"Referer": "https://site.example/"},
                hls=True,
            )
        )
        assert wrapped.video is not None
        assert wrapped.video.startswith("http://127.0.0.1:")
        assert wrapped.headers == {} and not wrapped.hls, "ffmpeg is handed a plain GET"
        status, playlist = await asyncio.to_thread(fetch, wrapped.video)
        assert status == 200
        segment = next(
            line for line in playlist.decode().splitlines() if line.startswith("http")
        )
        status, body = await asyncio.to_thread(fetch, segment)
        assert (status, body[:1]) == (200, b"\x47")
        assert segment.endswith(".ts"), "a segment with no extension is given one"
        assert upstream.asked[-1][0] == "/a%2Fb/seg%7E1", (
            "a signed address must reach the server exactly as written"
        )
        assert all(
            h.get("Referer") == "https://site.example/" for _, h in upstream.asked
        )
    finally:
        proxy.close()


async def test_a_local_address_with_a_wrong_signature_is_refused(upstream: Upstream):
    proxy = StreamProxy()
    try:
        wrapped = proxy.wrap(
            Streams(
                video=f"http://127.0.0.1:{upstream.port}/live/index.m3u8",
                headers={"Referer": "https://site.example/"},
            )
        )
        assert wrapped.video is not None
        parts = wrapped.video.split("/")
        parts[-2] = "0" * len(parts[-2])
        status, _ = await asyncio.to_thread(fetch, "/".join(parts))
        assert status == 404
        assert upstream.asked == [], "nothing was fetched for an unsigned address"
    finally:
        proxy.close()


def test_a_plain_stream_with_no_headers_is_left_alone():
    streams = Streams(video="https://v.example/file.mp4")
    assert StreamProxy().wrap(streams) is streams


async def test_an_upstream_refusal_is_passed_on_not_hidden(upstream: Upstream):
    proxy = StreamProxy()
    try:
        wrapped = proxy.wrap(
            Streams(
                video=f"http://127.0.0.1:{upstream.port}/live/index.m3u8",
                headers={"Referer": "https://wrong.example/"},
            )
        )
        assert wrapped.video is not None
        status, _ = await asyncio.to_thread(fetch, wrapped.video)
        assert status == 412
    finally:
        proxy.close()


async def test_a_range_the_player_asks_for_reaches_the_real_server(upstream: Upstream):
    proxy = StreamProxy()
    try:
        wrapped = proxy.wrap(
            Streams(
                video=f"http://127.0.0.1:{upstream.port}/file.mp4",
                headers={"Referer": "https://site.example/"},
            )
        )
        assert wrapped.video is not None
        _ = await asyncio.to_thread(fetch, wrapped.video, {"Range": "bytes=10-"})
        assert upstream.asked[-1][1].get("Range") == "bytes=10-"
    finally:
        proxy.close()


def test_twitch_announced_segments_are_all_offered_in_order():
    text = (
        "#EXTM3U\n#EXT-X-TARGETDURATION:2\n#EXTINF:2,live\nlive1.ts\n"
        "#EXT-X-TWITCH-PREFETCH:https://cdn.example/p1.ts\n"
        "#EXT-X-TWITCH-PREFETCH: https://cdn.example/p2.ts\n"
    )
    assert TwitchAds().ahead(text) == (
        "https://cdn.example/p1.ts",
        "https://cdn.example/p2.ts",
    )


@pytest.mark.parametrize(
    "rest", [0.0, 1.0], ids=["as it flows", "with the proxy waiting for room"]
)
async def test_a_player_hanging_up_mid_answer_is_not_an_error(
    caplog: pytest.LogCaptureFixture, rest: float
):
    async def slow(request: web.Request) -> web.StreamResponse:
        out = web.StreamResponse()
        _ = await out.prepare(request)
        try:
            for _ in range(1000):
                await out.write(b"x" * 64 * 1024)
                await asyncio.sleep(0.001)
        except ConnectionError:
            pass  # the proxy let go of it once its player did
        return out

    app = web.Application()
    _ = app.router.add_get("/{tail:.*}", slow)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    port = unused_port()
    await web.TCPSite(runner, "127.0.0.1", port).start()
    proxy = StreamProxy()
    try:
        wrapped = proxy.wrap(
            Streams(video=f"http://127.0.0.1:{port}/big.mp4", headers={"A": "b"})
        )
        assert wrapped.video is not None

        def hang_up(address: str) -> None:
            with urllib.request.urlopen(address, timeout=10) as reply:
                _ = reply.read(1024)
                time.sleep(rest)

        caplog.set_level(logging.ERROR, logger="aiohttp.server")
        await asyncio.to_thread(hang_up, wrapped.video)
        await asyncio.sleep(0.5)
        assert not [r for r in caplog.records if r.name == "aiohttp.server"], (
            "ffmpeg hangs up on every seek; that is not an error"
        )
    finally:
        proxy.close()
        await runner.cleanup()


def test_with_ad_cutting_off_nothing_is_cut_but_the_announced_segments_still_go():
    playlist = m3u8.loads(TWITCH)
    kept = TwitchAds(cut=False)
    assert kept.unwanted(playlist) == frozenset()
    text = TWITCH + "#EXT-X-TWITCH-PREFETCH:https://cdn.example/p1.ts\n"
    assert kept.ahead(text) == ("https://cdn.example/p1.ts",), "still close to live"


def test_the_proxy_extension_hands_its_settings_to_the_server():
    from strawberry_remote.ext.streamproxy.extension import StreamProxyExtension

    extension = StreamProxyExtension()
    wanted = ProxySettings(live_delay=3, ad_break_wait=10.0)
    extension.configure(wanted)
    assert extension.service()._server.settings == wanted


async def test_a_relayed_playlist_that_is_all_ads_is_answered_whole_after_the_set_wait():
    async def all_ads(request: web.Request) -> web.Response:
        return web.Response(
            text="#EXTM3U\n#EXT-X-TARGETDURATION:2\n#EXTINF:2,Amazon\nad.ts\n"
        )

    app = web.Application()
    _ = app.router.add_get("/{tail:.*}", all_ads)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    port = unused_port()
    await web.TCPSite(runner, "127.0.0.1", port).start()
    proxy = StreamProxy(ProxySettings(ad_break_wait=0.3))
    try:
        wrapped = proxy.wrap(
            Streams(video=f"http://127.0.0.1:{port}/live/index.m3u8", hls=True),
            TwitchAds(),
        )
        assert wrapped.video is not None
        status, body = await asyncio.wait_for(
            asyncio.to_thread(fetch, wrapped.video), timeout=8
        )
        lines = body.decode().splitlines()
        assert status == 200 and "#EXTINF:2,Amazon" in lines, "shown, not hung on"
        assert any(line.startswith("http://127.0.0.1:") for line in lines)
    finally:
        proxy.close()
        await runner.cleanup()
