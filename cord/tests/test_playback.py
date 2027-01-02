"""`Playback`: one player's media, followed and commanded, on a fake Straw Player."""

import asyncio
from pathlib import Path

import aiohttp
import pytest
from pydantic import SecretStr

from strawberry_cord.client import PlayerClient
from strawberry_cord.models import PlayerPatch, VoiceServerInfo
from strawberry_cord.playback import Playback
from strawberry_cord.tracks import SubtitleFile, SubtitleStream, codec_name
from strawberry_cord_testing.straw_player import PASSWORD, FakePlayer

from .support.sources import PLAN, Painted, looked

GUILD = "5"
VOICE = VoiceServerInfo(token="t", endpoint="e", session_id="s", channel_id="c")


@pytest.fixture
async def player():
    async with FakePlayer() as fake:
        yield fake


@pytest.fixture
async def link(player):
    async with aiohttp.ClientSession() as http:
        client = PlayerClient(
            http, player.base_url, SecretStr(PASSWORD), backoff=(0.01,)
        )
        await client.connect("42")
        yield client
        await client.close()


@pytest.fixture
async def playing(link):
    opened: list[Playback] = []

    async def play(source, **options) -> Playback:
        options.setdefault("video", True)
        options.setdefault("repeat", False)
        playback = Playback(link, GUILD, source, codec="H264", **options)
        await playback.open(PlayerPatch(voice=VOICE))
        opened.append(playback)
        return playback

    yield play
    for playback in opened:
        await playback.close()


async def test_opening_connects_and_plays_in_one_patch(player, playing):
    await playing(looked("https://media.test/v.mp4"))
    [body] = player.patches(GUILD)
    assert body["voice"]["token"] == "t"
    assert body["track"]["kind"] == "media"
    assert body["track"]["url"] == "https://media.test/v.mp4"
    assert body["track"]["loop"] is False


async def test_a_source_sought_before_it_plays_starts_there(player, playing):
    playback = await playing(
        looked("https://media.test/v.mp4", duration=100.0, start=42.0)
    )
    [body] = player.patches(GUILD)
    assert body["track"]["start"] == 42.0
    assert playback.position == 42.0


async def test_state_follows_player_updates_and_moves_between_them(player, playing):
    playback = await playing(looked("https://media.test/v.mp4", duration=100.0))
    assert playback.duration == 100.0 and playback.seekable
    await player.update(
        GUILD,
        position=10.0,
        duration=100.0,
        started=True,
        seekable=True,
        bufferedUntil=20.0,
        bufferBytes=[5000, 1.5],
        bufferComplete=False,
        codec="VP9",
    )
    await player.until(lambda: playback.buffered_until == 20.0)
    assert playback.started
    assert playback.buffer_bytes == (5000, 1.5)
    assert playback.codec == "VP9"
    first = playback.position
    await asyncio.sleep(0.2)
    assert 10.0 <= first < playback.position <= 11.0


async def test_pause_freezes_the_position_and_resume_sends_it_on(player, playing):
    playback = await playing(looked("https://media.test/v.mp4"))
    await player.update(GUILD, position=4.0, started=True, seekable=True, duration=60.0)
    await player.until(lambda: playback.position >= 4.0)
    playback.pause()
    assert playback.controls.paused
    await player.until(lambda: len(player.patches(GUILD)) == 2)
    frozen = playback.position
    await asyncio.sleep(0.1)
    assert playback.position == frozen >= 4.0
    playback.resume()
    assert not playback.controls.paused
    await player.until(lambda: len(player.patches(GUILD)) == 3)
    assert player.patches(GUILD)[1:] == [{"paused": True}, {"paused": False}]


async def test_seek_answers_at_once_and_tells_the_player(player, playing):
    playback = await playing(looked("https://media.test/v.mp4", duration=60.0))
    assert playback.seek(200.0) == 59.0  # as the Python engine: a second before the end
    assert playback.position == 59.0
    assert playback.seeking
    await player.until(lambda: len(player.patches(GUILD)) == 2)
    assert player.patches(GUILD)[-1] == {"position": 59.0}


async def test_a_live_stream_cannot_seek_or_refresh(playing):
    playback = await playing(looked("https://live.test/i.m3u8", duration=None))
    with pytest.raises(ValueError, match="cannot seek"):
        playback.seek(3.0)
    with pytest.raises(ValueError, match="cannot seek"):
        playback.skip(3.0)
    assert playback.refresh() is None


async def test_skip_and_refresh_use_their_endpoints(player, playing):
    playback = await playing(looked("https://media.test/v.mp4", duration=60.0))
    assert playback.skip(10.0) == pytest.approx(10.0, abs=0.5)
    assert playback.refresh() is not None
    await player.until(lambda: player.called("POST", "/refresh"))
    assert player.called("POST", "/skip")[0].body == {"seconds": 10.0}


async def test_a_stall_shows_the_slate_as_an_image_and_unstall_takes_it_down(
    player, playing
):
    playback = await playing(looked("https://media.test/v.mp4", duration=60.0))
    shown = Painted()
    assert not playback.stall(shown)  # nothing is read ahead yet: nothing to wait for
    await player.update(
        GUILD,
        position=8.0,
        started=True,
        seekable=True,
        duration=60.0,
        bufferedUntil=9.0,
    )
    await player.until(lambda: playback.buffered_until == 9.0)
    assert playback.stall(shown)
    assert playback.stalled and playback.started
    held = playback.position
    assert not playback.stall(shown)
    await player.until(lambda: len(player.patches(GUILD)) == 2)
    stall = player.patches(GUILD)[-1]["stall"]
    assert stall["kind"] == "image" and stall["loop"]
    assert Path(stall["url"]).read_bytes().startswith(b"\x89PNG")
    assert playback.unstall() == held
    assert playback.unstall() is None
    await player.until(lambda: len(player.patches(GUILD)) == 3)
    assert player.patches(GUILD)[-1] == {"stall": None}


async def test_finishing_is_told_for_the_current_track_only(player, playing):
    playback = await playing(looked("https://media.test/v.mp4"))
    current = player.patches(GUILD)[0]["track"]["id"]
    done: list[bool] = []
    playback.when_finished(lambda: done.append(True))
    await player.event(GUILD, "TrackEndEvent", track={"id": "other"}, reason="finished")
    await player.event(GUILD, "TrackEndEvent", track={"id": current}, reason="replaced")
    await asyncio.sleep(0.05)
    assert done == [] and not playback.finished
    await player.event(GUILD, "TrackEndEvent", track={"id": current}, reason="finished")
    await player.until(lambda: done)
    assert playback.finished and playback.controls.failure is None
    late: list[bool] = []
    playback.when_finished(lambda: late.append(True))
    assert late == [True]


async def test_a_track_that_fails_to_load_finishes_with_the_reason(player, playing):
    playback = await playing(looked("https://media.test/v.mp4"))
    current = player.patches(GUILD)[0]["track"]["id"]
    done: list[bool] = []
    playback.when_finished(lambda: done.append(True))
    await player.event(
        GUILD,
        "TrackExceptionEvent",
        track={"id": current},
        exception={"message": "404 from the host", "severity": "common"},
    )
    await player.event(
        GUILD, "TrackEndEvent", track={"id": current}, reason="loadFailed"
    )
    await player.until(lambda: done)
    assert playback.controls.failure == "404 from the host"


async def test_a_refused_track_fails_the_item(player, playing):
    playback = await playing(looked("https://media.test/v.mp4"))
    player.refuse_tracks = True
    done: list[bool] = []
    playback.play(looked("https://media.test/w.mp4"))
    playback.when_finished(lambda: done.append(True))
    await player.until(lambda: done)
    assert "cannot open the track" in (playback.controls.failure or "")


@pytest.mark.parametrize(
    ("video", "connection"), [(True, "stream"), (True, "voice"), (False, "voice")]
)
async def test_a_connection_gone_for_good_says_the_playback_is_lost(
    player, playing, video, connection
):
    playback = await playing(looked("https://media.test/v.mp4"), video=video)
    await player.event(GUILD, "ConnectionLostEvent", connection=connection)
    await asyncio.wait_for(playback.lost.wait(), 5)
    assert connection in (playback.controls.failure or "")


async def test_sound_alone_has_no_picture_to_preview_or_retune(playing):
    playback = await playing(looked("https://media.test/v.mp4"), video=False)
    assert playback.preview is None
    with pytest.raises(ValueError, match="no picture"):
        await playback.retune(PLAN)


async def test_a_new_player_session_means_the_stream_is_lost(player, playing):
    playback = await playing(looked("https://media.test/v.mp4"))
    await player.expire_sessions()
    await asyncio.wait_for(playback.lost.wait(), 5)


async def test_a_new_track_does_not_end_on_what_the_player_says_of_the_old_one(
    player, playing
):
    """The player answers a new track at once, with the state of the one it ended."""
    playback = await playing(looked("https://media.test/v.mp4", duration=3.0))
    first = player.patches(GUILD)[0]["track"]
    await player.event(GUILD, "TrackEndEvent", track=first, reason="finished")
    await player.until(lambda: playback.finished)
    playback.play(looked("https://media.test/w.mp4", duration=30.0))
    await player.until(lambda: len(player.patches(GUILD)) == 2)
    second = player.patches(GUILD)[-1]["track"]
    await player.update(GUILD, position=3.0, started=True, finished=True)
    await asyncio.sleep(0.1)
    assert not playback.finished and not playback.started
    assert playback.position == 0.0 and playback.duration == 30.0
    await player.event(GUILD, "TrackStartEvent", track=second)
    await player.update(GUILD, position=1.0, started=True, duration=30.0)
    await player.until(lambda: playback.started)
    assert 1.0 <= playback.position < 3.0
    assert not playback.finished


async def test_play_source_replaces_the_track_and_forgets_old_callbacks(
    player, playing
):
    playback = await playing(looked("https://media.test/v.mp4"))
    told: list[str] = []
    playback.when_finished(lambda: told.append("old"))
    nxt = looked("https://media.test/w.mp4", duration=30.0)
    playback.play(nxt, start=5.0)
    assert playback.source is nxt
    assert playback.position == 5.0 and not playback.started
    await player.until(lambda: len(player.patches(GUILD)) == 2)
    track = player.patches(GUILD)[-1]["track"]
    assert track["url"] == "https://media.test/w.mp4" and track["start"] == 5.0
    await player.event(
        GUILD, "TrackEndEvent", track={"id": track["id"]}, reason="finished"
    )
    await player.until(lambda: playback.finished)
    assert told == []


async def test_a_slate_plays_as_a_looping_image_and_is_sent_again_when_it_changes(
    player, playing
):
    shown = Painted()
    playback = await playing(shown)
    first = player.patches(GUILD)[0]["track"]
    assert first["kind"] == "image" and first["loop"] and first["audio"] is False
    assert not playback.seekable
    shown.colour = (200, 200, 0)
    await player.until(lambda: len(player.patches(GUILD)) == 2, timeout=5)
    second = player.patches(GUILD)[-1]["track"]
    assert second["resourceId"] != first["resourceId"]
    await player.event(GUILD, "ResourceReleasedEvent", resourceId=first["resourceId"])
    await player.until(lambda: not Path(first["url"]).exists())


async def test_retune_sends_the_plan_and_waits_for_it(player, playing):
    playback = await playing(looked("https://media.test/v.mp4"))
    await playback.retune(PLAN)
    assert player.patches(GUILD)[-1] == {
        "plan": {"width": 320, "height": 180, "fps": 30, "bitrate": 1_000_000}
    }


async def test_the_preview_is_fetched_only_while_someone_looks(player, playing):
    playback = await playing(looked("https://media.test/v.mp4"))
    preview = playback.preview
    assert preview is not None and preview.supported
    player.preview = b"\xff\xd8one"
    seen: list[bytes] = []
    stop = preview.listen(seen.append)
    await player.until(lambda: seen == [b"\xff\xd8one"])
    assert preview.latest == b"\xff\xd8one"
    stop()
    await player.until(lambda: len(player.patches(GUILD)) == 3)
    assert player.patches(GUILD)[1:] == [{"preview": True}, {"preview": False}]


async def test_stats_come_from_the_players_stream_counters(player, link, playing):
    playback = await playing(looked("https://media.test/v.mp4"))
    assert playback.stats() is None
    await player.send({"op": "stats", "streams": [{"guildId": "other", "slips": 9}]})
    await player.until(lambda: link.stats is not None)
    assert playback.stats() is None
    await player.send(
        {"op": "stats", "streams": [{"guildId": GUILD, "framesDropped": 7, "slips": 2}]}
    )
    await player.until(lambda: playback.stats() is not None)
    measured = playback.stats()
    assert measured is not None
    assert (measured.frames_dropped, measured.slips) == (7, 2)


def test_auto_asks_for_h264_and_an_unknown_codec_is_refused():
    assert codec_name("auto") == "H264"
    assert codec_name("vp9") == "VP9"
    with pytest.raises(ValueError, match="unknown codec"):
        codec_name("theora")


FILE = SubtitleFile(data=b"1\n", format="srt", offset=0.5)
FILE_ON_WIRE = {"data": "MQo=", "format": "srt", "offset": 0.5}


def captioned(subtitles):
    item = looked("https://media.test/v.mp4", duration=60.0)
    return item.model_copy(update={"subtitles": subtitles})


async def test_an_item_s_subtitles_go_with_it_and_not_to_the_next(player, playing):
    playback = await playing(captioned(FILE))
    assert playback.subtitles == FILE
    playback.play(looked("https://media.test/w.mp4"))
    assert playback.subtitles is None
    await player.until(lambda: len(player.patches(GUILD)) == 2)
    first, second = player.patches(GUILD)
    assert first["track"]["subtitles"] == FILE_ON_WIRE
    assert second["track"]["subtitles"] is None


async def test_subtitles_change_and_go_while_it_plays(player, playing):
    playback = await playing(captioned(None))
    inside = SubtitleStream(index=3)
    playback.show_subtitles(inside)
    playback.show_subtitles(inside)  # the same again: nothing to send
    await player.until(lambda: len(player.patches(GUILD)) == 2)
    playback.show_subtitles(None)
    await player.until(lambda: len(player.patches(GUILD)) == 3)
    shown = {"stream": 3, "offset": 0.0}
    assert player.patches(GUILD)[1:] == [{"subtitles": shown}, {"subtitles": None}]


async def test_subtitles_chosen_before_the_item_was_sent_are_sent_once(player, playing):
    playback = await playing(captioned(None))
    playback.play(looked("https://media.test/w.mp4"))
    playback.show_subtitles(FILE)
    playback.pause()
    await player.until(lambda: len(player.patches(GUILD)) == 3)
    _, track, paused = player.patches(GUILD)
    assert track["track"]["subtitles"] == FILE_ON_WIRE
    assert paused == {"paused": True}


async def test_a_picture_takes_no_subtitles(player, playing):
    playback = await playing(Painted())
    playback.show_subtitles(FILE)
    assert playback.subtitles is None


async def test_subtitles_the_player_cannot_show_are_dropped_and_told(player, playing):
    playback = await playing(captioned(FILE))
    told: list[str] = []
    stop = playback.watch_subtitles(told.append)

    async def refuse(track: str) -> None:
        info = {"id": track, "title": None, "live": False, "duration": None}
        await player.event(GUILD, "SubtitlesFailedEvent", track=info, reason="unread")
        await player.update(GUILD, position=float(len(track)), started=True)

    await refuse("another track")
    await player.until(lambda: playback.position >= 13.0)
    assert not told and playback.subtitles == FILE
    await refuse(player.patches(GUILD)[0]["track"]["id"])
    await player.until(lambda: told == ["unread"])
    assert playback.subtitles is None and not playback.finished
    stop()
