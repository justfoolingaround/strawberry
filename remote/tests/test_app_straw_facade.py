"""`LinkVoiceSession` against a fake Discord and a fake Straw Player: Python keeps
the gateway (join, stream create and delete), the player is told the rest."""

import asyncio

import pytest
from pydantic import SecretStr
from strawberry_cord_testing.straw_player import PASSWORD, FakePlayer

from strawberry_remote.core.facade import Strawberry, VoiceSession
from strawberry_remote.straw.facade import LinkVoiceSession, StrawLink
from strawberry_remote.straw.playback import RemotePlayback

from .support.app_link_sources import Looked, slate


@pytest.fixture
async def player():
    async with FakePlayer() as fake:
        yield fake


@pytest.fixture
async def joined(fake, player):
    async with Strawberry(fake.token) as client:
        link = StrawLink(base_url=player.base_url, password=SecretStr(PASSWORD))
        await link.start(client.gateway.user_id)
        try:
            voice = await link.join(
                client, fake.channel_id, fake.guild_id, region="fake-region"
            )
            yield voice
        finally:
            await link.close()


async def test_joining_goes_through_the_gateway_and_opens_a_player_session(
    fake, player, joined
):
    assert isinstance(joined, LinkVoiceSession)
    assert joined.voice.state.channel_id == fake.channel_id
    assert joined.player_id == fake.guild_id
    assert player.sockets[0]["User-Id"] == str(fake.user_id)
    assert fake.voice_state_updates[-1]["channel_id"] == fake.channel_id
    assert player.patches() == []  # nothing is connected until something plays


async def test_go_live_asks_discord_for_the_stream_and_hands_it_to_the_player(
    fake, player, joined
):
    shown, _paint = slate()
    async with joined.open_go_live(
        shown, codec="H264", rtx=True, audio=True
    ) as playback:
        assert isinstance(playback, RemotePlayback)
        assert playback.lost is not None and playback.preview is not None
        [body] = player.patches(fake.guild_id)
        assert body["voice"] == {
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
        assert fake.voice_sessions == []  # Python connects no media itself
    assert player.called("DELETE", f"/players/{fake.guild_id}")
    assert ("delete", {"stream_key": key}) in fake.stream_events


async def test_a_go_live_preview_is_uploaded_to_discord(fake, joined):
    shown, _paint = slate()
    async with joined.open_go_live(shown, preview=b"\x89PNGpreview"):
        pass
    assert fake.previews


async def test_the_stream_is_deleted_even_if_the_player_refuses(fake, player, joined):
    player.refuse_tracks = True
    with pytest.raises(Exception, match="cannot open the track"):
        async with joined.open_go_live(Looked("https://media.test/v.mp4")):
            pass
    assert [kind for kind, _ in fake.stream_events].count("delete") == 1


async def test_audio_sends_only_the_voice_and_a_media_track(fake, player, joined):
    async with joined.open_audio(
        Looked("https://media.test/song.m4a"), repeat=False
    ) as playback:
        assert playback.preview is None and playback.lost is None
        [body] = player.patches(fake.guild_id)
        assert "stream" not in body and "plan" not in body
        assert body["track"]["url"] == "https://media.test/song.m4a"
        assert body["track"]["audio"] is True
    assert player.called("DELETE", f"/players/{fake.guild_id}")


async def test_a_camera_turns_video_on_and_off_around_it(fake, player, joined):
    shown, _paint = slate()
    async with joined.open_camera(shown, codec="auto", repeat=False, audio=True):
        await fake.wait_for(
            lambda: fake.voice_state_updates[-1]["self_video"], what="video on"
        )
        stream = player.patches(fake.guild_id)[0]["stream"]
        assert (stream["mode"], stream["codec"], stream["token"]) == (
            "camera",
            "H264",
            "fake-voice-token",
        )
    await fake.wait_for(
        lambda: not fake.voice_state_updates[-1]["self_video"], what="video off"
    )


async def test_a_moved_voice_server_is_passed_on(fake, player, joined):
    shown, _paint = slate()
    async with joined.open_go_live(shown):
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
        await player.until(lambda: len(player.patches(fake.guild_id)) >= 3)
        moves = player.patches(fake.guild_id)[1:]
        assert {
            "voice": {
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


async def test_leave_lets_the_player_go_and_leaves_the_channel(fake, player, joined):
    await joined.leave()
    await fake.wait_for(
        lambda: fake.voice_state_updates[-1]["channel_id"] is None, what="a leave"
    )


async def test_request_stream_is_the_exchange_create_stream_connects(fake):
    async with Strawberry(fake.token) as client:
        voice: VoiceSession = await client.join(fake.channel_id, fake.guild_id)
        server = await asyncio.wait_for(
            client.gateway.request_stream(voice.voice, "fake-region"), 10
        )
        assert server.stream_key in fake.streams
        assert server.rtc_server_id == fake.streams[server.stream_key]["rtc_server_id"]
        assert (server.token, server.endpoint) == (
            "fake-stream-token",
            fake.voice_endpoint,
        )
        assert "fake-stream-token" not in repr(server)
        assert fake.voice_sessions == []
        await client.gateway.delete_stream(server.stream_key)
