"""A channel's live stream, asked for as streamlink asks for it."""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, Mock

import m3u8
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from strawberry_remote.ext.api import ExtensionError, Streams
from strawberry_remote.ext.twitch import client as client_module
from strawberry_remote.ext.twitch.client import Client
from strawberry_remote.ext.twitch.constants import CLIENT_ID, HASHES
from strawberry_remote.ext.twitch.extension import TwitchExtension
from strawberry_remote.ext.twitch.settings import TwitchSettings
from strawberry_remote.ext.twitch.variants import pick

AD_PLAYLIST = """#EXTM3U
#EXT-X-TARGETDURATION:2
#EXTINF:2,Amazon
promo.ts
#EXTINF:2,live
live1.ts
"""

MASTER = """#EXTM3U
#EXT-X-MEDIA:TYPE=VIDEO,GROUP-ID="audio_only",NAME="audio_only"
#EXT-X-STREAM-INF:BANDWIDTH=160000,CODECS="mp4a.40.2",VIDEO="audio_only"
https://cdn.example/audio_only.m3u8
#EXT-X-MEDIA:TYPE=VIDEO,GROUP-ID="720p60",NAME="720p60"
#EXT-X-STREAM-INF:BANDWIDTH=3000000,RESOLUTION=1280x720,VIDEO="720p60"
https://cdn.example/720.m3u8
#EXT-X-MEDIA:TYPE=VIDEO,GROUP-ID="chunked",NAME="1080p60"
#EXT-X-STREAM-INF:BANDWIDTH=6000000,RESOLUTION=1920x1080,VIDEO="chunked"
https://cdn.example/1080.m3u8
#EXT-X-MEDIA:TYPE=VIDEO,GROUP-ID="480p",NAME="480p"
#EXT-X-STREAM-INF:BANDWIDTH=1000000,RESOLUTION=852x480,VIDEO="480p"
https://cdn.example/480.m3u8
"""


@pytest.mark.parametrize(
    ("height", "expected"),
    [(720, "720"), (1080, "1080"), (1000, "720"), (480, "480"), (240, "480")],
    ids=["exact", "best", "between", "smallest exact", "none fits: the smallest"],
)
def test_one_muxed_variant_is_chosen_for_the_height_asked(height, expected):
    assert pick(MASTER, height) == f"https://cdn.example/{expected}.m3u8"


def test_a_variant_that_does_not_say_its_rate_is_not_taken_for_a_slow_one():
    """The bug this catches: a missing FRAME-RATE read as 0, so a 1080p variant
    that may be 60 fps passed on a device that keeps up with 1080p30 only."""
    master = """#EXTM3U
#EXT-X-STREAM-INF:BANDWIDTH=6000000,RESOLUTION=1920x1080
https://cdn.example/1080.m3u8
#EXT-X-STREAM-INF:BANDWIDTH=3000000,RESOLUTION=1280x720,FRAME-RATE=30.000
https://cdn.example/720.m3u8
"""
    points = ((720, 60), (1080, 30))
    assert pick(master, 1080, points) == "https://cdn.example/720.m3u8"
    assert pick(master, 1080, ((1080, 60),)) == "https://cdn.example/1080.m3u8"


def test_audio_only_is_never_chosen_and_nothing_to_choose_is_none():
    audio_only = MASTER.split("#EXT-X-MEDIA", 2)[0] + "\n".join(
        MASTER.splitlines()[1:4]
    )
    assert pick(audio_only, 1080) is None
    assert pick("#EXTM3U\n", 720) is None


class Gql:
    def __init__(self, answer: object) -> None:
        self.answer = answer
        self.asked: list[tuple[dict[str, str], dict]] = []
        self.usher: list[dict[str, str]] = []

    async def token(self, request: web.Request) -> web.Response:
        self.asked.append((dict(request.headers), await request.json()))
        return web.json_response(self.answer)

    async def playlist(self, request: web.Request) -> web.Response:
        self.usher.append({**request.query, "_referer": request.headers["Referer"]})
        return web.Response(text=MASTER)


async def test_the_live_playlist_is_asked_for_with_the_embedded_players_token(
    monkeypatch,
):
    gql = Gql({"data": {"streamPlaybackAccessToken": {"value": "T", "signature": "S"}}})
    app = web.Application()
    _ = app.router.add_post("/gql", gql.token)
    _ = app.router.add_get("/hls/{login}.m3u8", gql.playlist)
    async with TestServer(app) as server:
        base = str(server.make_url("")).rstrip("/")
        monkeypatch.setattr(client_module, "USHER_URL", base + "/hls/{login}.m3u8")
        client = Client(base)
        try:
            assert await client.playlist("fern") == MASTER
        finally:
            await client.close()
    headers, body = gql.asked[0]
    assert headers["Client-Id"] == CLIENT_ID
    assert "Client-Integrity" not in headers, "no browser check is answered"
    assert body["variables"] == {
        "isLive": True,
        "login": "fern",
        "isVod": False,
        "vodID": "",
        "playerType": "embed",
        "platform": "site",
    }
    assert (
        body["extensions"]["persistedQuery"]["sha256Hash"]
        == HASHES["PlaybackAccessToken"]
    )
    used = gql.usher[0]
    assert (used["sig"], used["token"], used["platform"]) == ("S", "T", "web")
    assert (
        used["fast_bread"] == "True" and used["_referer"] == "https://player.twitch.tv"
    )


async def test_a_token_that_is_refused_is_reported_not_worked_around(monkeypatch):
    gql = Gql({"data": {"streamPlaybackAccessToken": None}})
    app = web.Application()
    _ = app.router.add_post("/gql", gql.token)
    async with TestServer(app) as server:
        client = Client(str(server.make_url("")).rstrip("/"))
        try:
            with pytest.raises(ExtensionError):
                _ = await client.playlist("fern")
        finally:
            await client.close()
    assert len(gql.asked) == 1, "asked once, never retried with anything else"
    assert json.dumps(gql.asked[0][1]).count("Integrity") == 0


def attached(master: str | ExtensionError):
    extension = TwitchExtension()
    yt_dlp = Mock()
    yt_dlp.streams.return_value = Streams(video="https://yt-dlp.example/x")
    proxy = Mock()
    proxy.wrap.side_effect = lambda found, segments, follow=False: found
    host = Mock()
    host.service.side_effect = lambda name, kind: {
        "yt-dlp": yt_dlp,
        "stream-proxy": proxy,
    }[name]
    extension.attach(host)
    playlist = AsyncMock(
        side_effect=master if isinstance(master, ExtensionError) else None,
        return_value=master if isinstance(master, str) else None,
    )
    extension._client.playlist = playlist  # type: ignore[method-assign]
    return extension, yt_dlp, playlist, proxy


async def test_a_channel_plays_one_muxed_variant_with_the_players_headers():
    extension, yt_dlp, playlist, proxy = attached(MASTER)
    found = await extension.streams("https://www.twitch.tv/Fern", max_height=720)
    assert found is not None
    assert (found.video, found.audio, found.hls) == (
        "https://cdn.example/720.m3u8",
        None,
        True,
    ), "no separate audio stream to run ahead of the video"
    assert found.headers["Referer"] == "https://player.twitch.tv"
    playlist.assert_awaited_once_with("fern")
    yt_dlp.streams.assert_not_called()
    assert proxy.wrap.call_args.kwargs == {"follow": True}, (
        "a live channel is followed on a steady clock, as streamlink reads it"
    )


async def test_a_channel_twitch_will_not_give_a_playlist_for_is_left_to_yt_dlp():
    extension, yt_dlp, _, proxy = attached(ExtensionError("offline"))
    found = await extension.streams("https://www.twitch.tv/fern", max_height=720)
    assert found is not None and found.video == "https://yt-dlp.example/x"
    assert proxy.wrap.call_args.kwargs == {"follow": True}, (
        "still a live channel, whoever found its playlist"
    )


async def test_recordings_and_clips_are_not_live_and_go_to_yt_dlp():
    extension, yt_dlp, playlist, proxy = attached(MASTER)
    for path in ("videos/101", "fern/clip/Green-1"):
        _ = await extension.streams(f"https://www.twitch.tv/{path}", max_height=720)
    playlist.assert_not_awaited()
    assert yt_dlp.streams.call_count == 2
    assert all(c.kwargs == {"follow": False} for c in proxy.wrap.call_args_list)


@pytest.mark.parametrize("cut", [True, False])
async def test_cutting_ads_is_as_the_settings_say(cut):
    extension, _, _, proxy = attached(MASTER)
    extension.configure(TwitchSettings(cut_ads=cut))
    _ = await extension.streams("https://www.twitch.tv/fern", max_height=720)
    segments = proxy.wrap.call_args.args[1]
    assert bool(segments.unwanted(m3u8.loads(AD_PLAYLIST))) is cut
