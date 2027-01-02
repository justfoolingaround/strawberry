"""`VoiceSession` against a fake Discord and a fake Straw Player: Cord keeps
the gateway (join, stream create and delete), the player is told the rest."""

import asyncio
import time

import pytest
from pydantic import SecretStr

from strawberry_cord.discord import Discord
from strawberry_cord.facade import Cord, VoiceSession
from strawberry_cord.gateway import GatewayClosed
from strawberry_cord.playback import Playback
from strawberry_cord_testing.straw_player import TOKEN, FakePlayer

from .support.sources import PLAN, Painted, looked


@pytest.fixture
async def player():
    async with FakePlayer() as fake:
        yield fake


@pytest.fixture
async def joined(fake, player):
    async with Discord(fake.token) as discord:
        link = Cord(base_url=player.base_url, token=SecretStr(TOKEN))
        await link.connect()
        try:
            voice = await link.join(
                discord, fake.channel_id, fake.guild_id, region="fake-region"
            )
            yield voice
        finally:
            await link.close()


async def test_joining_goes_through_the_gateway_and_opens_a_player_session(
    fake, player, joined
):
    assert isinstance(joined, VoiceSession)
    assert joined.voice.state.channel_id == fake.channel_id
    assert len(player.sockets) == 1
    assert fake.voice_state_updates[-1]["channel_id"] == fake.channel_id
    assert player.patches() == []  # nothing is connected until something plays


async def test_go_live_asks_discord_for_the_stream_and_hands_it_to_the_player(
    fake, player, joined
):
    async with joined.open_go_live(
        Painted(), codec="H264", rtx=True, audio=True, plan=PLAN
    ) as playback:
        assert isinstance(playback, Playback)
        assert playback.preview is not None
        [body] = player.patches()
        assert body["voice"] == {
            "userId": str(fake.user_id),
            "serverId": fake.guild_id,
            "token": "fake-voice-token",
            "endpoint": fake.voice_endpoint,
            "sessionId": fake.gateways[0].session_id,
            "channelId": fake.channel_id,
        }
        stream = body["stream"]
        key = f"guild:{fake.guild_id}:{fake.channel_id}:{fake.user_id}"
        assert stream["streamKey"] == key
        assert stream["rtcServerId"] == fake.streams[key]["rtc_server_id"]
        assert stream["token"] == "fake-stream-token"
        assert (stream["codec"], stream["rtx"], stream["mode"]) == (
            "H264",
            True,
            "go_live",
        )
        assert body["plan"] == {
            "width": 320,
            "height": 180,
            "fps": 30,
            "bitrate": 1_000_000,
        }
        assert body["track"]["kind"] == "image"
        assert fake.voice_sessions == []  # Cord connects no media itself
    assert player.called("DELETE") and not player.sessions
    assert ("delete", {"stream_key": key}) in fake.stream_events


async def test_a_go_live_preview_is_uploaded_to_discord(fake, joined):
    async with joined.open_go_live(Painted(), preview=b"\x89PNGpreview"):
        pass
    assert fake.previews


async def test_without_a_plan_the_player_keeps_its_own(fake, player, joined):
    async with joined.open_go_live("https://media.test/v.mp4"):
        [body] = player.patches()
        assert "plan" not in body
        assert body["track"]["title"] == "v.mp4"


async def test_the_stream_is_deleted_even_if_the_player_refuses(fake, player, joined):
    player.refuse_tracks = True
    with pytest.raises(Exception, match="cannot open the track"):
        async with joined.open_go_live(looked("https://media.test/v.mp4")):
            pass
    assert [kind for kind, _ in fake.stream_events].count("delete") == 1


async def test_audio_sends_only_the_voice_and_a_media_track(fake, player, joined):
    async with joined.open_audio(
        looked("https://media.test/song.m4a"), repeat=False
    ) as playback:
        assert playback.preview is None
        [body] = player.patches()
        assert "stream" not in body and "plan" not in body
        assert body["track"]["url"] == "https://media.test/song.m4a"
        assert body["track"]["audio"] is True
    assert player.called("DELETE") and not player.sessions


async def test_a_camera_turns_video_on_and_off_around_it(fake, player, joined):
    async with joined.open_camera(Painted(), codec="auto", repeat=False, audio=True):
        await fake.wait_for(
            lambda: fake.voice_state_updates[-1]["self_video"], what="video on"
        )
        stream = player.patches()[0]["stream"]
        assert (stream["mode"], stream["codec"], stream["token"]) == (
            "camera",
            "H264",
            "fake-voice-token",
        )
    await fake.wait_for(
        lambda: not fake.voice_state_updates[-1]["self_video"], what="video off"
    )


async def test_a_moved_voice_server_is_passed_on(fake, player, joined):
    async with joined.open_go_live(Painted()):
        await fake.gateways[0].dispatch(
            "VOICE_SERVER_UPDATE",
            {
                "token": "moved-token",
                "guild_id": fake.guild_id,
                "endpoint": "moved.test",
            },
        )
        key = f"guild:{fake.guild_id}:{fake.channel_id}:{fake.user_id}"
        await fake.gateways[0].dispatch(
            "STREAM_SERVER_UPDATE",
            {"stream_key": key, "token": "moved-stream", "endpoint": "stream.test"},
        )
        await player.until(lambda: len(player.patches()) >= 3)
        moves = player.patches()[1:]
        assert {
            "voice": {
                "userId": str(fake.user_id),
                "serverId": fake.guild_id,
                "token": "moved-token",
                "endpoint": "moved.test",
                "sessionId": fake.gateways[0].session_id,
                "channelId": fake.channel_id,
            }
        } in moves
        stream = next(m["stream"] for m in moves if "stream" in m)
        assert (stream["token"], stream["endpoint"], stream["streamKey"]) == (
            "moved-stream",
            "stream.test",
            key,
        )


async def test_a_voice_server_that_went_away_is_not_passed_on_and_its_successor_is(
    fake, player, joined
):
    key = f"guild:{fake.guild_id}:{fake.channel_id}:{fake.user_id}"
    async with joined.open_go_live(Painted()):
        for endpoint in (None, "next.test"):
            for kind, server in (
                ("VOICE_SERVER_UPDATE", {"guild_id": fake.guild_id}),
                ("STREAM_SERVER_UPDATE", {"stream_key": key}),
            ):
                await fake.gateways[0].dispatch(
                    kind, {"token": "t", "endpoint": endpoint, **server}
                )
                await asyncio.sleep(0.05)
        await player.until(lambda: len(player.patches()) >= 3)
        moves = player.patches()[1:]
        assert [(m.get("voice") or m["stream"])["endpoint"] for m in moves] == [
            "next.test",
            "next.test",
        ]


async def test_a_voice_server_said_again_does_not_reconnect_the_player(
    fake, player, joined
):
    async with joined.open_go_live(Painted()):
        for token in ("fake-voice-token", "moved-token"):
            await fake.gateways[0].dispatch(
                "VOICE_SERVER_UPDATE",
                {
                    "token": token,
                    "guild_id": fake.guild_id,
                    "endpoint": fake.voice_endpoint,
                },
            )
            await asyncio.sleep(0.05)
        await player.until(lambda: len(player.patches()) >= 2)
        [move] = player.patches()[1:]
        assert move["voice"]["token"] == "moved-token"


async def test_a_gateway_closed_for_good_lets_everything_end_at_once(
    fake, player, joined
):
    started = time.monotonic()
    async with joined.open_go_live(Painted()):
        await fake.gateways[0].drop(4004)
        with pytest.raises(GatewayClosed, match="refused the token"):
            await joined.discord.gateway.ended()
    await joined.leave()
    assert time.monotonic() - started < 5
    assert player.called("DELETE") and not player.sessions


async def test_leave_lets_the_player_go_and_leaves_the_channel(fake, player, joined):
    await joined.leave()
    await fake.wait_for(
        lambda: fake.voice_state_updates[-1]["channel_id"] is None, what="a leave"
    )


async def test_request_stream_asks_discord_for_a_stream_and_its_server(fake):
    async with Discord(fake.token) as discord:
        joined = await discord.join(fake.channel_id, fake.guild_id)
        server = await asyncio.wait_for(
            discord.gateway.request_stream(joined.voice, "fake-region"), 10
        )
        assert server.stream_key in fake.streams
        assert server.rtc_server_id == fake.streams[server.stream_key]["rtc_server_id"]
        assert (server.token, server.endpoint) == (
            "fake-stream-token",
            fake.voice_endpoint,
        )
        assert "fake-stream-token" not in repr(server)
        assert fake.voice_sessions == []
        await discord.gateway.delete_stream(server.stream_key)
