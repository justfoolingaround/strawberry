"""Cord's client: connect and stay so, dispatch by session, and the REST calls."""

import asyncio

import aiohttp
import pytest
from pydantic import SecretStr

from strawberry_cord.client import PlayerClient, PlayerError
from strawberry_cord.models import (
    Ready,
    SessionPatch,
    SessionUpdate,
    TrackEndEvent,
    TrackRequest,
)
from strawberry_cord.tracks import media
from strawberry_cord_testing.straw_player import TOKEN, FakePlayer, state


@pytest.fixture
async def player():
    async with FakePlayer() as fake:
        yield fake


@pytest.fixture
async def http():
    async with aiohttp.ClientSession() as session:
        yield session


def client_for(player, http, token=TOKEN, **options) -> PlayerClient:
    options.setdefault("backoff", (0.01,))
    return PlayerClient(http, player.base_url, SecretStr(token), **options)


@pytest.fixture
async def link(player, http):
    client = client_for(player, http)
    await client.connect()
    yield client
    await client.close()


async def test_connecting_says_how_long_to_hold_what_plays(player, http):
    link = client_for(player, http, hold=30)
    ready = await link.connect()
    try:
        assert (ready.version, ready.resumed, ready.sessions) == ("2", False, ())
        assert player.sockets == [{"hold": "30"}]
        assert link.connected and link.open
    finally:
        await link.close()
    assert not link.connected and not link.open


async def test_a_wrong_token_is_refused(player, http):
    with pytest.raises(PlayerError) as refused:
        await client_for(player, http, token="wrong").connect()
    assert refused.value.status == 401


async def test_a_player_of_another_protocol_is_refused(player, http):
    player.version = "3"
    with pytest.raises(PlayerError, match="speaks protocol 3, not 2"):
        await client_for(player, http).connect()


async def test_messages_reach_only_their_sessions_subscriber(player, link):
    mine: list[object] = []
    theirs: list[object] = []
    link.subscribe("one", mine.append)
    link.subscribe("two", theirs.append)()  # and no more
    for sid in ("one", "two"):
        _ = await link.create(sid, SessionPatch())
        await player.send({"op": "sessionUpdate", "sessionId": sid, "state": state()})
        await player.send(
            {
                "op": "event",
                "sessionId": sid,
                "type": "TrackEndEvent",
                "track": {"id": "t"},
                "reason": "finished",
            }
        )
    await player.send({"op": "stats", "sessions": 2})
    await player.until(lambda: link.stats is not None)
    assert [type(message) for message in mine] == [SessionUpdate, TrackEndEvent]
    assert theirs == []
    assert link.stats.sessions == 2


async def test_a_dropped_connection_is_made_again_and_hears_what_it_missed(
    player, link
):
    seen: list[object] = []
    readies: list[Ready] = []
    link.subscribe("one", seen.append)
    link.on_ready(readies.append)
    _ = await link.create("one", SessionPatch())
    await player.drop_socket()
    await player.event("ConnectionLostEvent", connection="stream")
    await player.until(lambda: readies and seen)
    assert readies[0].resumed and link.resumes == 1
    assert [session.id for session in readies[0].sessions] == ["one"]
    assert seen[0].type == "ConnectionLostEvent"


async def test_a_restarted_player_has_nothing_of_ours(player, link):
    readies: list[Ready] = []
    link.subscribe("one", lambda _message: None)
    link.on_ready(readies.append)
    _ = await link.create("one", SessionPatch())
    await player.restart()
    await player.until(lambda: readies)
    assert not readies[0].resumed and readies[0].sessions == ()


async def test_sessions_an_earlier_run_left_are_ended(player, http):
    first = client_for(player, http)
    await first.connect()
    for sid in ("left", "kept"):
        _ = await first.create(sid, SessionPatch())
    await first.close()
    second = client_for(player, http)
    second.subscribe("kept", lambda _message: None)
    await second.connect()
    try:
        await player.until(lambda: player.called("DELETE"))
        await asyncio.sleep(0.05)
        assert list(player.sessions) == ["kept"]
    finally:
        await second.close()


async def test_a_connection_taken_over_is_not_taken_back(player, http, link):
    told: list[str] = []
    link.on_gone(told.append)
    other = client_for(player, http)
    await other.connect()
    try:
        await player.until(lambda: told)
        assert "another program" in told[0]
        await asyncio.sleep(0.1)
        assert other.connected and len(player.sockets) == 2
    finally:
        await other.close()


async def test_a_player_away_too_long_is_told_once_and_still_awaited(http):
    async with FakePlayer() as first:
        port = first.port
        link = client_for(first, http, patience=0.1)
        await link.connect()
    told: list[str] = []
    link.on_gone(told.append)
    try:
        await asyncio.sleep(0.4)
        assert told == ["the player does not answer any more"]
        async with FakePlayer(port=port) as second:
            await second.until(lambda: link.connected)
    finally:
        await link.close()


async def test_rest_calls_reach_their_session(player, link):
    assert (await link.node()).version == "2"
    assert (await link.fetch_stats()).uptime_ms == 5
    assert await link.session("one") is None
    made = await link.create("one", SessionPatch(paused=True))
    assert made.id == "one" and made.state.paused
    changed = await link.update("one", SessionPatch(paused=False))
    assert not changed.state.paused
    put, patch = player.called("PUT")[0], player.called("PATCH")[0]
    assert put.path == patch.path == "/v2/sessions/one"
    assert (put.body, patch.body) == ({"paused": True}, {"paused": False})
    assert [session.id for session in await link.sessions()] == ["one"]
    assert await link.skip("one", 5.0) == 5.0
    assert await link.refresh("one") == 5.0
    assert await link.preview("one") is None
    player.preview = b"\xff\xd8jpeg"
    assert await link.preview("one") == b"\xff\xd8jpeg"
    await link.end("one")
    await link.end("one")  # gone already: not an error
    assert len(player.called("DELETE", "/sessions/one")) == 2


async def test_a_refusal_carries_the_players_words_and_its_code(player, link):
    player.refuse_tracks = True
    with pytest.raises(PlayerError, match="cannot open the track") as refused:
        await link.create(
            "one", SessionPatch(track=TrackRequest(kind="media", id="t", url="/x"))
        )
    assert (refused.value.status, refused.value.code) == (400, "bad_request")
    player.refuse_sessions = 1
    with pytest.raises(PlayerError, match="no room") as full:
        await link.create("one", SessionPatch())
    assert (full.value.status, full.value.code) == (503, "no_capacity")


async def test_a_command_waits_for_the_connection(player, http):
    link = client_for(player, http)
    pending = asyncio.ensure_future(link.create("one", SessionPatch()))
    await asyncio.sleep(0.05)
    assert not pending.done()
    await link.connect()
    try:
        assert (await pending).id == "one"
    finally:
        await link.close()


async def test_media_is_described_without_a_connection(player, http):
    player.media = {
        "duration": 12.5,
        "video": {
            "codec": "h264",
            "width": 1920,
            "height": 1080,
            "fps": 59.94,
            "bitrate": None,
            "pixelFormat": "yuv420p",
            "bFrames": True,
        },
        "audio": None,
        "subtitles": [{"index": 2, "codec": "ass", "language": "jpn", "text": True}],
    }
    found = await client_for(player, http).probe(
        media("https://a.example/v.mp4?sig=1", headers=(("Referer", "r"),))
    )
    assert not player.sockets
    assert player.calls[-1].body == {
        "url": "https://a.example/v.mp4?sig=1",
        "headers": [["Referer", "r"]],
    }
    assert found.duration == 12.5 and found.audio is None
    assert found.video is not None and found.video.pixel_format == "yuv420p"
    assert found.video.b_frames and found.video.fps == 59.94
    assert [(s.index, s.language, s.text) for s in found.subtitles] == [
        (2, "jpn", True)
    ]


async def test_what_cannot_be_read_is_an_error_and_no_picture_is_not(player, http):
    link = client_for(player, http)
    player.media = None
    with pytest.raises(PlayerError) as refused:
        await link.probe(media("/films/broken.mkv"))
    assert refused.value.status == 422
    assert await link.still(media("/music/song.flac"), 3.0) is None
    assert player.calls[-1].body == {
        "url": "/music/song.flac",
        "headers": [],
        "at": 3.0,
        "maxWidth": 640,
    }
    player.still = b"\xff\xd8"
    assert await link.still(media("/films/a.mkv"), 3.0, width=320) == b"\xff\xd8"
