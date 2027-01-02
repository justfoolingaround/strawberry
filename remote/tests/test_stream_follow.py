"""A live playlist followed as one stream: which segments go out, and when it reloads."""

from __future__ import annotations

import asyncio
import contextlib
import http.client
import io
import urllib.error
import urllib.request
from collections.abc import AsyncIterator
from datetime import UTC, datetime

import av
import m3u8
import pytest
from aiohttp import web
from aiohttp.test_utils import unused_port
from strawberry_cord_testing.media import fragment, make_clip

from strawberry_remote.ext.api import Streams
from strawberry_remote.ext.streamproxy.follow import (
    Init,
    Next,
    followable,
    next_segments,
)
from strawberry_remote.ext.streamproxy.playlist import SegmentFilter
from strawberry_remote.ext.streamproxy.service import StreamProxy
from strawberry_remote.ext.streamproxy.settings import ProxySettings

BASE = "https://cdn.example/live/index.m3u8"


def playlist(
    *names: str,
    duration: float = 2.0,
    ended: bool = False,
    target: int = 2,
    first: int = 0,
) -> str:
    lines = [
        "#EXTM3U",
        f"#EXT-X-TARGETDURATION:{target}",
        f"#EXT-X-MEDIA-SEQUENCE:{first}",
    ]
    for name in names:
        lines += [f"#EXTINF:{duration},", name]
    if ended:
        lines.append("#EXT-X-ENDLIST")
    return "\n".join(lines) + "\n"


def full(*names: str) -> tuple[str, ...]:
    return tuple(f"https://cdn.example/live/{n}" for n in names)


def sent(look: Next) -> tuple[str, ...]:
    return tuple(piece.address for piece in look.fresh)


class Announcing(SegmentFilter):
    """Cuts segments named `ad*`; announces `next.ts` as being made."""

    def unwanted(self, playlist: m3u8.M3U8) -> frozenset[int]:
        return frozenset(
            at
            for at, s in enumerate(playlist.segments)
            if (s.uri or "").startswith("ad")
        )

    def ahead(self, text: str) -> tuple[str, ...]:
        return ("next.ts",)


def test_the_first_look_starts_the_live_edge_back_from_the_newest_segment():
    look = next_segments(
        playlist("a.ts", "b.ts", "c.ts", "d.ts"), BASE, None, segments=None, edge=2
    )
    assert sent(look) == full("c.ts", "d.ts")
    assert look.newest == 3, "the older segments count as done, or are sent late"


def test_a_later_look_sends_only_what_is_new_in_order():
    look = next_segments(
        playlist("b.ts", "c.ts", "d.ts", first=1), BASE, 1, segments=None, edge=1
    )
    assert sent(look) == full("c.ts", "d.ts")
    assert [p.number for p in look.fresh] == [2, 3]


def test_announced_segments_are_the_live_edge_and_go_out_once_they_are_listed():
    first = next_segments(
        playlist("a.ts", "b.ts"), BASE, None, segments=Announcing(), edge=2
    )
    assert sent(first) == full("b.ts", "next.ts"), "a segment still being made is sent"
    later = next_segments(
        playlist("b.ts", "next.ts", first=1), BASE, first.newest, segments=None, edge=2
    )
    assert sent(later) == (), "the announced segment, once finished, is not sent again"


def test_an_announced_segment_listed_under_another_address_is_not_sent_twice():
    first = next_segments(
        playlist("a.m4s", "b.m4s"), BASE, None, segments=Announcing(), edge=1
    )
    assert sent(first) == full("next.ts")
    later = next_segments(
        playlist("b.m4s", "done.m4s", "c.m4s", first=1),
        BASE,
        first.newest,
        segments=None,
        edge=1,
    )
    assert sent(later) == full("c.m4s"), (
        "Twitch renames a fragmented MP4 segment once it is finished; "
        + "its number stays, so it is known"
    )


def test_only_kept_segments_count_as_done_and_an_empty_look_forgets_nothing():
    look = next_segments(
        playlist("a.ts", "ad1.ts", "ad2.ts"), BASE, None, segments=Announcing(), edge=3
    )
    assert look.newest == 0, "a break passed whole later still has its segments"
    empty = next_segments(playlist(first=3), BASE, 2, segments=None, edge=3)
    assert empty.newest == 2


def test_cut_segments_are_never_sent_and_nothing_is_announced_after_a_cut():
    look = next_segments(
        playlist("a.ts", "ad1.ts", "ad2.ts"), BASE, None, segments=Announcing(), edge=3
    )
    assert sent(look) == full("a.ts")
    assert not look.held


def test_a_playlist_that_is_all_cut_is_held():
    look = next_segments(
        playlist("ad1.ts", "ad2.ts"), BASE, None, segments=Announcing(), edge=3
    )
    assert (sent(look), look.held) == ((), True)


def test_a_playlist_with_nothing_listed_yet_is_not_a_break():
    look = next_segments(playlist(), BASE, None, segments=Announcing(), edge=3)
    assert (sent(look), look.held) == ((), False), "nothing was cut; it is just early"


def test_it_reloads_after_one_segment_when_something_was_new_else_after_half_a_target():
    news = next_segments(
        playlist("a.ts", duration=1.5), BASE, None, segments=None, edge=3
    )
    same = next_segments(
        playlist("a.ts", duration=1.5), BASE, news.newest, segments=None, edge=3
    )
    assert (news.reload, same.reload) == (1.5, 1.0)


def test_the_end_of_the_list_ends_the_stream():
    look = next_segments(
        playlist("a.ts", ended=True), BASE, None, segments=None, edge=3
    )
    assert look.ended


def test_only_a_media_playlist_can_be_followed():
    assert followable(playlist("a.ts"))
    assert not followable("#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=1\nv.m3u8\n")


class Live:
    """A live CDN: three short segments, the last one slow to finish, then the end.

    Nothing new is listed while it is slow, so reloads come every half target (0.5 s)."""

    SLOW = 1.6

    def __init__(self) -> None:
        self.port = 0
        self.reloads_while_slow = 0
        self.slow_running = False
        self.over = False
        self.referers: set[str | None] = set()

    async def handle(self, request: web.Request) -> web.StreamResponse:
        self.referers.add(request.headers.get("Referer"))
        if request.path.endswith(".m3u8"):
            if self.slow_running:
                self.reloads_while_slow += 1
            names = ("one.ts", "gone.ts", "slow.ts")
            return web.Response(
                text=playlist(*names, duration=0.2, ended=self.over, target=1)
            )
        if request.path.endswith("gone.ts"):
            return web.Response(status=404)
        out = web.StreamResponse()
        _ = await out.prepare(request)
        if request.path.endswith("slow.ts"):
            self.slow_running = True
            await out.write(b"S1")
            await asyncio.sleep(self.SLOW)
            await out.write(b"S2")
            self.slow_running = False
            self.over = True
        else:
            await out.write(b"ONE")
        _ = await out.write_eof()
        return out


@pytest.fixture
async def live() -> AsyncIterator[Live]:
    found = Live()
    app = web.Application()
    _ = app.router.add_get("/{tail:.*}", found.handle)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    found.port = unused_port()
    await web.TCPSite(runner, "127.0.0.1", found.port).start()
    yield found
    await runner.cleanup()


def read_all(address: str) -> bytes:
    with urllib.request.urlopen(address, timeout=20) as reply:
        return reply.read()


async def test_a_followed_stream_is_its_segments_in_order_with_the_sources_headers(
    live: Live,
):
    proxy = StreamProxy(ProxySettings(live_delay=3))  # all three listed
    try:
        wrapped = proxy.wrap(
            Streams(
                video=f"http://127.0.0.1:{live.port}/live/index.m3u8",
                headers={"Referer": "https://site.example/"},
                hls=True,
            ),
            follow=True,
        )
        assert wrapped.video is not None and wrapped.video.endswith(".ts")
        body = await asyncio.to_thread(read_all, wrapped.video)
        assert body == b"ONES1S2", "a refused segment is gone; the rest arrive whole"
        assert live.referers == {"https://site.example/"}
    finally:
        proxy.close()


async def test_the_playlist_keeps_being_reloaded_while_a_segment_is_still_arriving(
    live: Live,
):
    proxy = StreamProxy(ProxySettings(live_delay=3))  # all three listed
    try:
        wrapped = proxy.wrap(
            Streams(video=f"http://127.0.0.1:{live.port}/live/index.m3u8", hls=True),
            follow=True,
        )
        assert wrapped.video is not None
        _ = await asyncio.to_thread(read_all, wrapped.video)
        assert live.reloads_while_slow >= 2, (
            "reloads keep their own clock; waiting on a download is how a player "
            "falls behind the live edge"
        )
    finally:
        proxy.close()


def test_a_stream_that_is_not_a_playlist_is_never_followed():
    proxy = StreamProxy()
    try:
        wrapped = proxy.wrap(
            Streams(video="https://v.example/file.mp4", headers={"Referer": "x"}),
            follow=True,
        )
        assert wrapped.video is not None and "/follow/" not in wrapped.video
    finally:
        proxy.close()


class AllAds:
    """A CDN in a break that never ends: every listed segment is an ad."""

    def __init__(self) -> None:
        self.port = 0
        self.looks = 0

    async def handle(self, request: web.Request) -> web.StreamResponse:
        if request.path.endswith(".m3u8"):
            self.looks += 1
            return web.Response(
                text=playlist("ad1.ts", "ad2.ts", ended=self.looks > 1, target=1)
            )
        return web.Response(body=request.path.rsplit("/", 1)[-1].encode())


async def test_a_break_that_outlasts_the_wait_is_passed_whole_not_left_silent():
    cdn = AllAds()
    app = web.Application()
    _ = app.router.add_get("/{tail:.*}", cdn.handle)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    cdn.port = unused_port()
    await web.TCPSite(runner, "127.0.0.1", cdn.port).start()
    proxy = StreamProxy(ProxySettings(ad_break_wait=0.3))
    try:
        wrapped = proxy.wrap(
            Streams(video=f"http://127.0.0.1:{cdn.port}/live/index.m3u8", hls=True),
            Announcing(),
            follow=True,
        )
        assert wrapped.video is not None
        body = await asyncio.to_thread(read_all, wrapped.video)
        assert body == b"ad1.tsad2.ts"
    finally:
        proxy.close()
        await runner.cleanup()


class Frozen:
    """A live CDN whose playlist stops moving: the same two segments for ever."""

    def __init__(self) -> None:
        self.port = 0

    async def handle(self, request: web.Request) -> web.StreamResponse:
        if request.path.endswith(".m3u8"):
            return web.Response(text=playlist("a.ts", "b.ts", duration=0.2, target=1))
        return web.Response(body=request.path.rsplit("/", 1)[-1].encode())


@pytest.fixture
async def frozen() -> AsyncIterator[Frozen]:
    found = Frozen()
    app = web.Application()
    _ = app.router.add_get("/{tail:.*}", found.handle)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    found.port = unused_port()
    await web.TCPSite(runner, "127.0.0.1", found.port).start()
    yield found
    await runner.cleanup()


class Broken(SegmentFilter):
    def unwanted(self, playlist: m3u8.M3U8) -> frozenset[int]:
        raise RuntimeError("a playlist this filter did not expect")


def status_of(address: str) -> int:
    try:
        with urllib.request.urlopen(address, timeout=10) as reply:
            _ = reply.read()
            return reply.status
    except urllib.error.HTTPError as exc:
        return exc.code


async def test_a_source_filter_that_fails_ends_the_stream_instead_of_hanging_it(
    frozen: Frozen,
):
    proxy = StreamProxy()
    try:
        wrapped = proxy.wrap(
            Streams(video=f"http://127.0.0.1:{frozen.port}/live/index.m3u8", hls=True),
            Broken(),
            follow=True,
        )
        assert wrapped.video is not None
        status = await asyncio.wait_for(asyncio.to_thread(status_of, wrapped.video), 8)
        assert status == 502, "the player is told, so it fails instead of waiting"
    finally:
        proxy.close()


async def test_a_playlist_that_stops_moving_ends_the_stream(
    frozen: Frozen, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr("strawberry_remote.ext.streamproxy.server.STALL_SECONDS", 0.6)
    proxy = StreamProxy()
    try:
        wrapped = proxy.wrap(
            Streams(video=f"http://127.0.0.1:{frozen.port}/live/index.m3u8", hls=True),
            follow=True,
        )
        assert wrapped.video is not None
        body = await asyncio.wait_for(asyncio.to_thread(read_all, wrapped.video), 8)
        assert body == b"a.tsb.ts", "what there was went out, then the stream ended"
    finally:
        proxy.close()


def ended(address: str) -> str:
    """How a read that is waiting on a stream finished."""
    try:
        return f"status {status_of(address)}"
    except (OSError, http.client.HTTPException) as exc:
        return type(exc).__name__


class Always(SegmentFilter):
    def unwanted(self, playlist: m3u8.M3U8) -> frozenset[int]:
        return frozenset(range(len(playlist.segments)))


async def test_stopping_the_proxy_ends_a_stream_a_player_is_still_waiting_on(
    frozen: Frozen,
):
    proxy = StreamProxy()
    wrapped = proxy.wrap(
        Streams(video=f"http://127.0.0.1:{frozen.port}/live/index.m3u8", hls=True),
        Always(),
        follow=True,
    )
    assert wrapped.video is not None
    reading = asyncio.ensure_future(asyncio.to_thread(ended, wrapped.video))
    await asyncio.sleep(0.5)
    assert not reading.done(), "an ad break is being waited out"
    await asyncio.to_thread(proxy.close)
    how = await asyncio.wait_for(reading, 5)
    assert how in {"RemoteDisconnected", "status 502"}, how


class Stamped:
    """A finished playlist whose segments say when they were captured."""

    def __init__(self) -> None:
        self.port = 0

    async def handle(self, request: web.Request) -> web.StreamResponse:
        if request.path.endswith(".m3u8"):
            text = playlist("a.ts", "b.ts", "c.ts", ended=True).replace(
                "#EXT-X-TARGETDURATION:2\n",
                "#EXT-X-TARGETDURATION:2\n#EXT-X-PROGRAM-DATE-TIME:2026-12-20T12:00:00Z\n",
            )
            return web.Response(text=text)
        return web.Response(body=b"x")


async def test_the_proxy_says_when_a_moment_of_a_followed_stream_was_captured():
    cdn = Stamped()
    app = web.Application()
    _ = app.router.add_get("/{tail:.*}", cdn.handle)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    cdn.port = unused_port()
    await web.TCPSite(runner, "127.0.0.1", cdn.port).start()
    proxy = StreamProxy(ProxySettings(live_delay=3))  # from the first segment
    try:
        wrapped = proxy.wrap(
            Streams(video=f"http://127.0.0.1:{cdn.port}/live/index.m3u8", hls=True),
            follow=True,
        )
        assert wrapped.video is not None
        _ = await asyncio.to_thread(read_all, wrapped.video)
        noon = datetime(2026, 12, 20, 12, 0, 0, tzinfo=UTC).timestamp()
        assert proxy.captured_at(wrapped.video, 2.5) == noon + 2.5
        elsewhere = wrapped.video.replace("/follow/", "/elsewhere/")
        assert proxy.captured_at(elsewhere, 2.5) is None, "only a followed stream"
    finally:
        proxy.close()
        await runner.cleanup()


def test_fragmented_mp4_pieces_carry_their_init_section_announced_ones_too():
    text = (
        '#EXTM3U\n#EXT-X-TARGETDURATION:2\n#EXT-X-MAP:URI="init.mp4"\n'
        + "#EXTINF:2,\na.m4s\n"
        + '#EXT-X-MAP:URI="both.mp4",BYTERANGE="100@20"\n#EXTINF:2,\nb.m4s\n'
    )
    assert followable(text), "fragmented MP4 is followed, with its init sections"
    look = next_segments(text, BASE, None, segments=Announcing(), edge=3)
    assert [p.init for p in look.fresh] == [
        Init("https://cdn.example/live/init.mp4"),
        Init("https://cdn.example/live/both.mp4", "bytes=20-119"),
        Init("https://cdn.example/live/both.mp4", "bytes=20-119"),
    ]


def test_an_init_range_without_an_offset_starts_at_the_beginning():
    text = '#EXTM3U\n#EXT-X-MAP:URI="i.mp4",BYTERANGE="8"\n#EXTINF:2,\na.m4s\n'
    (piece,) = next_segments(text, BASE, None, segments=None, edge=1).fresh
    assert piece.init == Init("https://cdn.example/live/i.mp4", "bytes=0-7")


class Fragmented:
    """A finished live stream of fragmented MP4: one init section, a fragment a second.

    With `switch`, the fragments from the fourth on name a second init section,
    taken as a range of a larger file."""

    def __init__(self, init: bytes, fragments: list[bytes], *, switch: bool) -> None:
        self.init, self.fragments, self.switch = init, fragments, switch
        self.port = 0
        self.asked: list[tuple[str, str | None]] = []

    def text(self) -> str:
        lines = ["#EXTM3U", "#EXT-X-TARGETDURATION:1", '#EXT-X-MAP:URI="init.mp4"']
        for at in range(len(self.fragments)):
            if self.switch and at == 3:
                lines.append(
                    f'#EXT-X-MAP:URI="both.mp4",BYTERANGE="{len(self.init)}@4"'
                )
            lines += ["#EXTINF:1.0,", f"f{at}.m4s"]
        return "\n".join([*lines, "#EXT-X-ENDLIST"]) + "\n"

    async def handle(self, request: web.Request) -> web.StreamResponse:
        name = request.path.rsplit("/", 1)[1]
        self.asked.append((name, request.headers.get("Range")))
        if name.endswith(".m3u8"):
            return web.Response(text=self.text())
        if name == "init.mp4":
            return web.Response(body=self.init)
        if name == "both.mp4":
            whole = b"JUNK" + self.init + b"MORE"
            start, end = request.headers["Range"].removeprefix("bytes=").split("-")
            return web.Response(status=206, body=whole[int(start) : int(end) + 1])
        return web.Response(body=self.fragments[int(name[1:].removesuffix(".m4s"))])


@contextlib.asynccontextmanager
async def serving(cdn: Fragmented) -> AsyncIterator[str]:
    """`cdn` followed from its first fragment."""
    app = web.Application()
    _ = app.router.add_get("/{tail:.*}", cdn.handle)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    cdn.port = unused_port()
    await web.TCPSite(runner, "127.0.0.1", cdn.port).start()
    proxy = StreamProxy(ProxySettings(live_delay=len(cdn.fragments)))
    try:
        wrapped = proxy.wrap(
            Streams(video=f"http://127.0.0.1:{cdn.port}/live/index.m3u8", hls=True),
            follow=True,
        )
        assert wrapped.video is not None
        yield wrapped.video
    finally:
        proxy.close()
        await runner.cleanup()


@pytest.fixture(scope="module")
def fragments(tmp_path_factory: pytest.TempPathFactory) -> tuple[bytes, list[bytes]]:
    folder = tmp_path_factory.mktemp("fmp4")
    return fragment(make_clip(folder / "clip.mp4", seconds=4), folder / "frag.mp4")


def played(address: str) -> tuple[float, float, str]:
    """Seconds of picture and of sound decoded from `address`, and its type."""
    with urllib.request.urlopen(address, timeout=20) as reply:
        kind = reply.headers["Content-Type"]
        body = reply.read()
    seen = {"video": 0.0, "audio": 0.0}
    with av.open(io.BytesIO(body)) as container:
        for frame in container.decode(*container.streams):
            if isinstance(frame, av.VideoFrame) and frame.time is not None:
                seen["video"] = max(seen["video"], frame.time)
            elif isinstance(frame, av.AudioFrame) and frame.time is not None:
                seen["audio"] = max(seen["audio"], frame.time)
    return seen["video"], seen["audio"], kind


async def test_a_followed_fragmented_mp4_stream_plays_picture_and_sound(
    fragments: tuple[bytes, list[bytes]],
):
    cdn = Fragmented(*fragments, switch=False)
    async with serving(cdn) as address:
        video, audio, kind = await asyncio.to_thread(played, address)
    assert kind == "video/mp4"
    assert video > 3.5 and audio > 3.5, "all four seconds, both streams"
    assert [n for n, _ in cdn.asked].count("init.mp4") == 1, "the init goes out once"


async def test_a_new_init_section_goes_out_before_the_fragments_that_need_it(
    fragments: tuple[bytes, list[bytes]],
):
    init, pieces = fragments
    cdn = Fragmented(init, pieces, switch=True)
    async with serving(cdn) as address:
        body = await asyncio.to_thread(read_all, address)
    expected = init + b"".join(pieces[:3]) + init + b"".join(pieces[3:])
    assert body == expected
    assert ("both.mp4", f"bytes=4-{len(init) + 3}") in cdn.asked, "only its range"
