"""Cord's client: connect, resume, dispatch by guild, and the REST calls."""

import asyncio

import aiohttp
import pytest
from pydantic import SecretStr

from strawberry_cord.client import PlayerClient, PlayerError
from strawberry_cord.models import PlayerPatch, PlayerUpdate, Ready, TrackEndEvent
from strawberry_cord.tracks import media
from strawberry_cord_testing.straw_player import PASSWORD, FakePlayer


@pytest.fixture
async def player():
    async with FakePlayer() as fake:
        yield fake


@pytest.fixture
async def http():
    async with aiohttp.ClientSession() as session:
        yield session


def client_for(player, http, password=PASSWORD, **options) -> PlayerClient:
    return PlayerClient(
        http, player.base_url, SecretStr(password), backoff=(0.01,), **options
    )


async def test_connect_reads_ready_and_asks_to_be_resumable(player, http):
    link = client_for(player, http, resume_timeout=30)
    ready = await link.connect("42")
    try:
        assert ready == Ready(
            op="ready", resumed=False, session_id="session-1", version="1"
        )
        assert link.session_id == "session-1"
        headers = player.sockets[0]
        assert headers["User-Id"] == "42"
        assert headers["Client-Name"].startswith("strawberry-cord/")
        assert "Session-Id" not in headers
        assert player.sessions["session-1"].resuming
        assert player.sessions["session-1"].timeout == 30
    finally:
        await link.close()


async def test_a_wrong_password_is_refused(player, http):
    link = client_for(player, http, password="wrong")
    with pytest.raises(PlayerError) as refused:
        await link.connect("42")
    assert refused.value.status == 401


async def test_messages_reach_only_their_guilds_subscribers(player, http):
    link = client_for(player, http)
    await link.connect("42")
    mine: list[object] = []
    theirs: list[object] = []
    link.subscribe("1", mine.append)
    undo = link.subscribe("2", theirs.append)
    undo()
    try:
        await player.update("1", position=3.0)
        await player.update("2", position=9.0)
        await player.event("1", "TrackEndEvent", track={"id": "t"}, reason="finished")
        await player.send({"op": "stats", "players": 1})
        await player.until(lambda: len(mine) == 2 and link.stats is not None)
        assert isinstance(mine[0], PlayerUpdate)
        assert mine[0].state.position == 3.0
        assert isinstance(mine[1], TrackEndEvent)
        assert theirs == []
        assert link.stats.players == 1
    finally:
        await link.close()


async def test_a_dropped_socket_resumes_the_session_and_replays_what_it_missed(
    player, http
):
    link = client_for(player, http)
    await link.connect("42")
    seen: list[object] = []
    readies: list[Ready] = []
    link.subscribe("1", seen.append)
    link.on_ready(readies.append)
    try:
        await player.drop_sockets()
        await player.event("1", "ConnectionLostEvent", connection="stream")
        await player.until(lambda: readies and seen)
        assert readies[0].resumed
        assert player.sockets[-1]["Session-Id"] == "session-1"
        assert link.resumes == 1
        assert seen[0].type == "ConnectionLostEvent"
    finally:
        await link.close()


async def test_a_session_the_player_forgot_comes_back_new(player, http):
    link = client_for(player, http)
    await link.connect("42")
    readies: list[Ready] = []
    link.on_ready(readies.append)
    try:
        await player.expire_sessions()
        await player.until(lambda: readies)
        assert not readies[0].resumed
        assert link.session_id == "session-2"
    finally:
        await link.close()


async def test_rest_calls_reach_the_session_and_guild(player, http):
    link = client_for(player, http)
    await link.connect("42")
    try:
        assert (await link.info()).version == "1"
        assert (await link.fetch_stats()).uptime_ms == 5
        assert await link.player("7") is None
        updated = await link.update_player(
            "7", PlayerPatch(paused=True), no_replace=True
        )
        assert updated.guild_id == "7"
        assert updated.state.paused
        call = player.called("PATCH", "/players/7")[0]
        assert call.path == "/v1/sessions/session-1/players/7"
        assert call.query == {"noReplace": "true"}
        assert call.body == {"paused": True}
        assert [p.guild_id for p in await link.players()] == ["7"]
        assert await link.skip("7", 5.0) == 5.0
        assert await link.refresh("7") == 5.0
        assert await link.preview("7") is None
        player.preview = b"\xff\xd8jpeg"
        assert await link.preview("7") == b"\xff\xd8jpeg"
        await link.destroy_player("7")
        await link.destroy_player("7")  # gone already: not an error
        assert len(player.called("DELETE", "/players/7")) == 2
    finally:
        await link.close()


async def test_a_refusal_carries_the_players_message(player, http):
    link = client_for(player, http)
    await link.connect("42")
    player.refuse_tracks = True
    try:
        from strawberry_cord.models import TrackRequest

        with pytest.raises(PlayerError, match="cannot open the track") as refused:
            await link.update_player(
                "7", PlayerPatch(track=TrackRequest(kind="media", id="t", url="/x"))
            )
        assert refused.value.status == 400
    finally:
        await link.close()


async def test_rest_waits_for_a_session(player, http):
    link = client_for(player, http)
    pending = asyncio.ensure_future(link.players())
    await asyncio.sleep(0.05)
    assert not pending.done()
    await link.connect("42")
    try:
        assert await pending == ()
    finally:
        await link.close()


async def test_media_is_described_without_a_session(player, http):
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


async def test_another_user_s_session_is_not_resumed(player, http):
    link = client_for(player, http)
    await link.connect("42")
    await link.close()
    await link.connect("43")
    try:
        assert player.sockets[1]["User-Id"] == "43"
        assert "Session-Id" not in player.sockets[1]
    finally:
        await link.close()
