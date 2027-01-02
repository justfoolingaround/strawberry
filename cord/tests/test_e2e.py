"""End to end through Cord: the real `straw-player` against a fake Discord.

Cord keeps only the gateway; the player binary holds the voice and stream connections.
These are the scenarios the pre-split Python engine passed (its `test_e2e_flow.py`,
`test_e2e_crypto.py` and `test_e2e_sync.py`), judged by the same viewer. The player runs on
the wall clock, so these runs take real time. See "FakeDiscord parity" in
`player/crates/straw-voice/NOTES.md` for the Python-only scenarios that do not carry over.
"""

import asyncio
import json
from dataclasses import dataclass
from itertools import pairwise
from pathlib import Path

import pytest

from strawberry_cord import Cord, Discord
from strawberry_cord.gateway import DiscordGateway
from strawberry_cord.models import PlanPatch
from strawberry_cord.tracks import Media, SubtitleFile, SubtitleStream, media
from strawberry_cord_testing.binary import BINARY, NEEDS_PLAYER
from strawberry_cord_testing.decode import decode_opus, decode_video
from strawberry_cord_testing.fake_discord import (
    AES,
    XCHACHA,
    FakeDiscord,
    ReceivedFrame,
    VoiceSession,
)
from strawberry_cord_testing.media import SYNC_MARKS, make_clip, make_sync_clip
from strawberry_cord_testing.sync import (
    LIP_SYNC_SECONDS,
    WATCHED_SECONDS,
    apart,
    beeps,
    flashes,
    gaps,
    starts_a_picture,
)

from .support.client import LinkJoined, link_go_live, link_voice_audio

pytestmark = NEEDS_PLAYER

PYTHON_ENGINE_OPS = Path(__file__).parent / "golden" / "python_engine_ops.json"
"""The first JSON voice ops the pre-split Python engine sent for the clip (commit 9754ebf)."""

CAMERA = PlanPatch(width=426, height=240, fps=15, bitrate=400_000)

CODECS = ["H264", "H265", "VP8", "VP9", "AV1"]

KEYFRAME_SECONDS = 1.5
"""How soon after a PLI a key frame must reach the viewer: the encoder's one-second GOP,
with room for the frames already on their way."""

FAIL_FAST_SECONDS = 5.0
"""How soon a connection that cannot work must be reported lost (the Python handshake
fails within this too, instead of waiting out its 30 s timeout)."""


@dataclass(frozen=True)
class Run:
    """What a viewer recorded over a whole stream, taken after it ended."""

    session: VoiceSession
    stream_events: list[tuple[str, object]]
    stream_left_behind: bool


_RUNS: dict[tuple[str, tuple[tuple[str, object], ...]], Run] = {}


async def viewed(clip: Path, codec: str = "H264", **fake_options: object) -> Run:
    """Stream `clip` through the player once per configuration until a viewer has 40
    video and 25 audio frames, leave, and return the record."""
    key = (codec, tuple(sorted(fake_options.items())))
    if key not in _RUNS:
        with pytest.MonkeyPatch.context() as patch:
            async with FakeDiscord(**fake_options) as fake:
                patch.setattr(DiscordGateway, "DISCORD_API_ENDPOINT", fake.api_endpoint)
                async with link_go_live(fake, clip, codec=codec) as (_, _, session):
                    await fake.wait_for(
                        lambda: len(session.video_frames()) >= 40, what="video frames"
                    )
                    await fake.wait_for(
                        lambda: len(session.audio_frames()) >= 25, what="audio"
                    )
                await fake.wait_for(
                    lambda: any(kind == "delete" for kind, _ in fake.stream_events),
                    what="STREAM_DELETE",
                )
                _RUNS[key] = Run(session, list(fake.stream_events), bool(fake.streams))
    return _RUNS[key]


# -- test_e2e_flow -----------------------------------------------------------


@pytest.mark.parametrize("codec", CODECS)
async def test_every_codec_reaches_a_viewer_decodable(clip, codec):
    session = (await viewed(clip, codec)).session

    assert session.codec == codec
    assert session.undecryptable == 0, "viewer could not authenticate the transport"
    assert all(f.encrypted for f in session.video_frames()), "video was not E2EE"

    pictures = decode_video(codec, session.video_frames())
    assert len(pictures) >= 0.8 * len(session.video_frames()), "viewer lost frames"
    assert (pictures[0].width, pictures[0].height) == (320, 240)


@pytest.mark.parametrize("codec", ["H264", "VP8"])
async def test_a_camera_s_picture_and_sound_go_out_on_the_voice_connection(
    fake, clip, codec
):
    async with Cord(BINARY) as cord, Discord(fake.token) as discord:
        voice = await cord.join(discord, fake.channel_id, fake.guild_id)
        async with voice.open_camera(str(clip), codec=codec, audio=True, plan=CAMERA):
            session = await fake.wait_for_session("voice")
            await fake.wait_for(lambda: len(session.video_frames()) >= 40, what="video")
            await fake.wait_for(lambda: len(session.audio_frames()) >= 25, what="audio")
    assert not fake.stream_events, "a camera is not a Go Live stream"
    assert session.codec == codec and session.undecryptable == 0
    assert all(f.encrypted for f in session.video_frames()), "video was not E2EE"
    pictures = decode_video(codec, session.video_frames())
    assert len(pictures) >= 0.8 * len(session.video_frames()), "viewer lost frames"
    assert (pictures[0].width, pictures[0].height) == (CAMERA.width, CAMERA.height)
    assert decode_opus(session.audio_frames())
    announced = [
        s for d in fake.video_announcements for s in d["streams"] if s["active"]
    ]
    assert announced[-1]["type"] == "video", "a camera, not a shared screen"
    assert announced[-1]["max_framerate"] == CAMERA.fps


async def test_the_pictures_change_from_a_camera_to_go_live_and_back(fake, clip):
    """Each is closed before the other opens: the voice connection is joined again without
    (then with) a picture, and what is sent still decodes."""
    async with Cord(BINARY) as cord, Discord(fake.token) as discord:
        voice = await cord.join(discord, fake.channel_id, fake.guild_id)
        for turn in ("voice", "stream", "voice"):
            seen = len(fake.voice_sessions)
            opened = voice.open_go_live if turn == "stream" else voice.open_camera
            async with opened(str(clip), codec="H264", plan=CAMERA):

                def pictures(turn: str = turn, seen: int = seen) -> list[ReceivedFrame]:
                    return [
                        frame
                        for session in fake.voice_sessions[seen:]
                        if session.kind == turn
                        for frame in session.video_frames()
                    ]

                await fake.wait_for(lambda: len(pictures()) >= 20, what=turn)
            assert len(decode_video("H264", pictures())) >= 16


async def test_vp9_descriptor_describes_the_plain_frame(clip):
    session = (await viewed(clip, "VP9")).session
    assert len(session.video_frames()) >= 20
    assert session.descriptor_failures == []


@pytest.mark.parametrize("mode", [AES, XCHACHA])
async def test_either_transport_cipher_works(clip, mode):
    session = (await viewed(clip, modes=(mode,))).session
    assert session.mode == mode
    assert session.undecryptable == 0
    assert len(decode_video("H264", session.video_frames())) >= 8


async def test_without_dave_media_is_transport_only(clip):
    session = (await viewed(clip, dave=False)).session
    assert not any(f.encrypted for f in session.video_frames())
    assert len(decode_video("H264", session.video_frames())) >= 8


async def test_audio_is_opus_at_20ms(clip):
    audio = (await viewed(clip)).session.audio_frames()
    assert all(f.encrypted for f in audio), "audio was not E2EE"
    samples = sum(f.samples for f in decode_opus(audio))
    assert samples == 960 * len(audio), "every opus frame must be 20 ms"
    steps = {b.rtp_timestamp - a.rtp_timestamp for a, b in pairwise(audio)}
    assert steps == {960}, f"audio rtp clock must step 960/frame, saw {steps}"


async def test_video_clock_matches_the_frame_rate(clip):
    video = (await viewed(clip)).session.video_frames()
    steps = {b.rtp_timestamp - a.rtp_timestamp for a, b in pairwise(video)}
    assert steps == {3000}, f"90 kHz clock at 30 fps steps 3000, saw {steps}"


async def test_the_wire_is_clean(clip):
    session = (await viewed(clip)).session
    for ssrc, stats in session.stats.items():
        assert stats.gaps == 0, f"ssrc {ssrc}: sequence gaps"
        assert stats.reordered == 0, f"ssrc {ssrc}: reordering"
        assert stats.timestamps_went_backwards == 0
        assert max(stats.sizes) <= 1200 + 16 + 4 + 12, "datagram over the MTU"
    assert session.stats[session.video_ssrc].packets > 20


async def test_audio_and_video_start_together(clip):
    session = (await viewed(clip)).session
    first_video = session.video_frames()[0].arrived
    first_audio = session.audio_frames()[0].arrived
    assert abs(first_video - first_audio) < 0.5, "streams did not start together"


async def test_the_stream_is_announced_then_deleted(clip):
    run = await viewed(clip)
    ops = run.session.ops
    announce = next(i for i, (op, d) in enumerate(ops) if op == 12 and d["streams"])
    speaking = next(i for i, (op, _) in enumerate(ops) if op == 5)
    assert speaking < announce, "speaking must precede the video announcement"
    video = ops[announce][1]
    assert video["streams"][0]["max_resolution"] == {
        "type": "fixed",
        "width": 320,
        "height": 240,
    }
    assert video["video_ssrc"] == run.session.video_ssrc
    assert not run.stream_left_behind, "the stream outlived the connection"


async def test_sender_reports_are_sent(clip):
    session = (await viewed(clip)).session
    assert any(p[1] == 200 for p in session.rtcp_in), "no RTCP sender report"


async def test_dave_nonces_reach_the_viewer_in_order(clip):
    session = (await viewed(clip)).session
    assert not session.dave_failures, session.dave_failures


async def test_a_4_mbps_stream_arrives_whole_from_its_first_picture(fake, tmp_path):
    """The default plan, on a picture that needs all of it: big key frames, no backlog."""
    plan = PlanPatch(width=1280, height=720, fps=30, bitrate=4_000_000)
    busy = make_clip(tmp_path / "busy.mp4", width=1280, height=720, noise=24)
    async with link_go_live(fake, busy, plan=plan) as (_, _, session):
        await fake.wait_for(lambda: len(session.video_frames()) >= 120, what="video")
    frames = session.video_frames()
    first, last = frames[0], frames[-1]
    assert not session.dave_failures, session.dave_failures
    assert all(stats.gaps == 0 for stats in session.stats.values())
    elapsed = last.arrived - first.arrived
    sent = sum(len(f.data) for f in frames) * 8 / elapsed
    assert sent > 2_500_000, f"only {sent / 1e6:.2f} Mb/s got through"
    behind = elapsed - (last.rtp_timestamp - first.rtp_timestamp) / 90_000
    assert behind < 0.25, f"the last picture came {behind:.2f} s late"
    assert len(decode_video("H264", frames)) == len(frames)


async def test_seeking_a_busy_stream_never_cuts_a_picture_in_two(fake, tmp_path):
    """Half a picture would run into the next one, and the viewer could read neither."""
    plan = PlanPatch(width=1280, height=720, fps=30, bitrate=4_000_000)
    busy = make_clip(tmp_path / "busy.mp4", width=1280, height=720, noise=24)
    async with link_go_live(fake, busy, plan=plan) as (_, playback, session):
        for wanted in range(20, 121, 20):
            await fake.wait_for(
                lambda wanted=wanted: len(session.video_frames()) >= wanted,
                what="video",
            )
            playback.seek(0.5)
    assert not session.dave_failures, session.dave_failures


async def test_frames_are_delivered_in_real_time(fake, clip):
    """30 fps video must arrive at ~30 fps, not as a burst and not slowly."""
    async with link_go_live(fake, clip) as (_, _, session):
        await fake.wait_for(lambda: len(session.video_frames()) >= 60, what="60 frames")
    video = session.video_frames()
    elapsed = video[-1].arrived - video[0].arrived
    rate = (len(video) - 1) / elapsed
    assert 24 <= rate <= 36, f"{rate:.1f} fps delivered for a 30 fps clip"


async def test_audio_only_in_a_voice_channel(fake, clip):
    async with link_voice_audio(fake, clip) as (_, _, session):
        await fake.wait_for(lambda: len(session.audio_frames()) >= 25, what="audio")
    assert session.kind == "voice"
    assert not session.video_frames()
    assert session.video_ssrc not in session.stats
    assert session.undecryptable == 0
    assert all(f.encrypted for f in session.audio_frames()), "audio was not E2EE"


async def test_keyframe_request_is_answered(fake, clip):
    async with link_go_live(fake, clip) as (_, _, session):
        await fake.wait_for(lambda: len(session.video_frames()) >= 10, what="frames")
        before = len(session.video_frames())
        session.send_pli()
        await fake.wait_for(
            lambda: len(session.video_frames()) > before + 1, what="frames after PLI"
        )
        # Python replays its cached key frame at once; the player's encoder starts a
        # picture every second (its GOP), which bounds how long a viewer waits.
        await fake.wait_for(
            lambda: any(
                starts_a_picture(f.data) for f in session.video_frames()[before:]
            ),
            KEYFRAME_SECONDS,
            "a key frame after the PLI",
        )


@pytest.mark.parametrize("rtx", [True, False], ids=["rtx-on", "rtx-off"])
async def test_a_nack_is_answered_with_a_retransmission_only_when_rtx_is_on(
    fake, clip, rtx
):
    async with link_go_live(fake, clip, rtx=rtx) as (_, _, session):
        await fake.wait_for(lambda: len(session.video_frames()) >= 10, what="frames")
        lost_sequence = session.video_frames()[3].first_sequence
        session.send_nack([lost_sequence])
        if rtx:
            await fake.wait_for(lambda: session.rtx_packets, what="a retransmission")
        else:
            await fake.wait_for(
                lambda: len(session.video_frames()) >= 25, what="frames"
            )
    if rtx:
        packet = session.rtx_packets[0]
        assert packet.ssrc == session.rtx_ssrc
        assert int.from_bytes(packet.payload[:2], "big") == lost_sequence
    else:
        assert not session.rtx_packets


async def test_pause_holds_the_stream_and_resume_continues_it(fake, clip):
    async with link_go_live(fake, clip) as (_, playback, session):
        await fake.wait_for(lambda: len(session.video_frames()) >= 10, what="frames")
        playback.pause()
        await asyncio.sleep(0.4)
        held = len(session.video_frames())
        await asyncio.sleep(0.6)
        assert len(session.video_frames()) - held <= 1, (
            "frames kept flowing while paused"
        )
        playback.resume()
        await fake.wait_for(
            lambda: len(session.video_frames()) > held + 5, what="resume"
        )


async def test_paused_from_the_start_holds_it(fake, clip):
    async with link_go_live(fake, clip, paused=True) as (_, playback, session):
        await asyncio.sleep(1.0)
        assert len(session.video_frames()) <= 1, "it played although paused"
        playback.resume()
        await fake.wait_for(lambda: len(session.video_frames()) >= 5, what="resume")


# -- test_e2e_crypto ---------------------------------------------------------


GREEN = b"""[Script Info]
ScriptType: v4.00+
PlayResX: 320
PlayResY: 240
[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, Outline, Shadow, Alignment
Style: Default,sans-serif,20,&H00FF00,0,0,7
[Events]
Format: Layer, Start, End, Style, Text
Dialogue: 0,0:00:00.00,0:01:00.00,Default,{\\pos(80,60)\\p1}m 0 0 l 160 0 160 120 0 120
"""
"""A green box over the middle of the picture, all the time."""


async def test_subtitles_reach_the_viewer_and_go_when_told(fake, clip):
    """On a playing stream, without it ending: none, a file's, then none again."""

    def green(frames: list[ReceivedFrame]) -> list[bool]:
        pictures = decode_video("H264", frames)
        assert pictures, "nothing decodes"
        middle = [
            p.to_image().getpixel((p.width // 2, p.height // 2)) for p in pictures
        ]
        return [g > 180 and r < 90 and b < 90 for r, g, b in middle]

    drawn = SubtitleFile(data=GREEN, format="ass")
    async with link_go_live(fake, clip) as (_, playback, session):
        refused: list[str] = []
        _ = playback.watch_subtitles(refused.append)
        seen: list[list[bool]] = []
        for subtitles in (None, drawn, None):
            playback.show_subtitles(subtitles)
            await asyncio.sleep(0.5)
            before = len(session.video_frames())
            await fake.wait_for(
                lambda before=before: len(session.video_frames()) >= before + 45,
                what="pictures",
            )
            seen.append(green(session.video_frames()[before:]))
        playback.show_subtitles(SubtitleStream(index=9))
        await fake.wait_for(lambda: refused, what="the refusal")
        assert playback.subtitles is None and not playback.finished
    assert not any(seen[0]) and all(seen[1]) and not any(seen[2])


@pytest.mark.parametrize(
    "server",
    [
        pytest.param({"modes": ("xsalsa20_poly1305",)}, id="nothing-we-support"),
        pytest.param({"select_mode": "aead_made_up_rtpsize"}, id="unknown-mode-chosen"),
    ],
)
async def test_an_unusable_cipher_fails_fast(monkeypatch, clip, server):
    async with FakeDiscord(**server) as fake:
        monkeypatch.setattr(DiscordGateway, "DISCORD_API_ENDPOINT", fake.api_endpoint)
        loop = asyncio.get_running_loop()
        started = loop.time()
        async with link_go_live(fake, clip) as (_, playback, _session):
            await fake.wait_for(
                playback.lost.is_set, FAIL_FAST_SECONDS, "the stream to be lost"
            )
        assert loop.time() - started < FAIL_FAST_SECONDS + 2
        assert not any(s.udp_addr and s.packets for s in fake.voice_sessions)


async def test_a_server_choosing_a_different_supported_mode_is_followed(
    monkeypatch, clip
):
    async with FakeDiscord(modes=(AES, XCHACHA), select_mode=XCHACHA) as fake:
        monkeypatch.setattr(DiscordGateway, "DISCORD_API_ENDPOINT", fake.api_endpoint)
        async with link_go_live(fake, clip) as (_, _, session):
            await fake.wait_for(lambda: len(session.video_frames()) >= 8, what="frames")
        assert session.select_protocol is not None
        assert session.select_protocol["data"]["mode"] == AES
        assert session.mode == XCHACHA
        assert session.undecryptable == 0
        assert len(decode_video("H264", session.video_frames())) >= 6


# -- the player dies ---------------------------------------------------------


async def killed(joined: LinkJoined) -> None:
    """Kill the player as an out-of-memory killer would: no clean-up, no goodbye."""
    process = joined.link.process
    assert process is not None and process._process is not None
    process._process.kill()


@pytest.mark.parametrize("dead", [False, True], ids=["same-details", "details-dead"])
async def test_a_player_killed_mid_song_plays_on_by_itself(fake, tmp_path, dead):
    clip = make_clip(tmp_path / "long.mp4", seconds=30)
    async with link_go_live(fake, clip, repeat=False) as (joined, playback, first):
        await fake.wait_for(lambda: len(first.video_frames()) >= 60, what="video")
        stopped_at = playback.position
        session = playback.session_id
        if dead:  # as Discord may have it: whoever comes back must join anew
            fake.dead_tokens = {"fake-voice-token", "fake-stream-token"}
            fake.voice_token, fake.stream_token = "voice-2", "stream-2"
        before = len(fake.voice_sessions)
        await killed(joined)

        def back() -> bool:
            later = [s for s in fake.voice_sessions[before:] if s.kind == "stream"]
            return bool(later) and len(later[-1].video_frames()) >= 30

        await fake.wait_for(back, 30, "the picture to come back")
        await fake.wait_for(lambda: playback.started, what="the player to say so")
        assert playback.session_id != session and not playback.lost.is_set()
        assert stopped_at - 1.0 <= playback.position < stopped_at + 10.0
        again = fake.voice_sessions[-1]
        pictures = decode_video("H264", again.video_frames())
        assert len(pictures) >= 0.8 * len(again.video_frames())
        assert again.undecryptable == 0
        assert [k for k, _ in fake.stream_events].count("create") == (2 if dead else 1)
    await fake.wait_for(lambda: not fake.streams, what="the stream to be deleted")


# -- test_e2e_sync -----------------------------------------------------------


async def watched(
    source: Media, before: Media | None = None, marks: int = len(SYNC_MARKS)
) -> list[float]:
    """Stream `source` through the player (after `before`, switched to as the app does)
    and return the flash-to-beep gaps the viewer saw."""
    with pytest.MonkeyPatch.context() as patch:
        async with FakeDiscord() as fake:
            patch.setattr(DiscordGateway, "DISCORD_API_ENDPOINT", fake.api_endpoint)
            first = before or source
            async with link_go_live(fake, first, repeat=before is not None) as (
                _,
                playback,
                session,
            ):
                skip_v = skip_a = 0
                if before is not None:
                    await asyncio.sleep(1.5)
                    playback.play(source)
                    # The switch is a request away, not instant as in process: what
                    # went out before the new item started is the old item's.
                    await fake.wait_for(lambda: playback.started, what="the new item")
                    skip_v = len(session.video_frames())
                    skip_a = len(session.audio_frames())
                await asyncio.sleep(WATCHED_SECONDS)
                video = session.video_frames()[skip_v:]
                audio = session.audio_frames()[skip_a:]
    return gaps(flashes(video), beeps(audio), marks)


async def test_a_flash_and_its_beep_arrive_together(tmp_path: Path):
    clip = make_sync_clip(tmp_path / "sync.mp4")
    seen = await watched(media(str(clip)))
    assert all(abs(g) < LIP_SYNC_SECONDS for g in seen), seen


async def test_sound_that_starts_later_than_the_picture_stays_in_step(tmp_path: Path):
    clip = make_sync_clip(tmp_path / "late.mp4", audio_from=1.0)
    seen = await watched(media(str(clip)))
    assert all(abs(g) < LIP_SYNC_SECONDS for g in seen), (
        f"{seen}: both streams run on the file's clock, not each on its own"
    )


async def test_picture_and_sound_from_separate_files_stay_in_step(tmp_path: Path):
    video = make_sync_clip(tmp_path / "video.mp4", audio=False)
    audio = make_sync_clip(tmp_path / "audio.m4a", video=False, audio_from=1.0)
    seen = await watched(apart(video, audio))
    assert all(abs(g) < LIP_SYNC_SECONDS for g in seen), (
        f"{seen}: a lookup's two halves share one clock"
    )


async def test_switching_to_an_item_keeps_it_in_step(tmp_path: Path):
    clip = make_sync_clip(tmp_path / "sync.mp4")
    before = media(str(make_clip(tmp_path / "before.mp4")))
    seen = await watched(media(str(clip)), before)
    assert all(abs(g) < LIP_SYNC_SECONDS for g in seen), seen


async def test_starting_part_way_into_separate_files_lands_on_the_same_moment(
    tmp_path: Path,
):
    video = make_sync_clip(tmp_path / "video.mp4", audio=False)
    audio = make_sync_clip(tmp_path / "audio.m4a", video=False, audio_from=1.0)
    source = apart(video, audio, start=2.0)
    later = [m for m in SYNC_MARKS if m > 2.0]
    seen = await watched(source, marks=len(later))
    assert all(abs(g) < LIP_SYNC_SECONDS for g in seen), (
        f"{seen}: two seconds in is the same moment for picture and sound"
    )


# -- the wire, against the Python engine's -------------------------------------


_ECHOED = ("t", "address", "port", "rtc_connection_id")
"""Fields that differ between any two runs: clocks, ports and what the server handed out."""


def _json_ops(session: VoiceSession) -> dict[str, object]:
    """The first payload of each JSON op the client sent, SSRCs and addresses masked."""
    masked = {session.ssrc, session.video_ssrc, session.rtx_ssrc}

    def mask(value: object) -> object:
        if isinstance(value, dict):
            return {k: mask(v) for k, v in value.items() if k not in _ECHOED}
        if isinstance(value, list):
            return [mask(v) for v in value]
        return "ssrc" if isinstance(value, int) and value in masked else value

    first: dict[str, object] = {}
    for op, payload in session.ops:
        if op in (0, 1, 5) or (
            op == 12 and isinstance(payload, dict) and payload["streams"]
        ):
            first.setdefault(str(op), mask(payload))
    return first


def python_engine(kind: str) -> dict[str, object]:
    return json.loads(PYTHON_ENGINE_OPS.read_text())[kind]


async def test_the_player_says_what_the_python_engine_said(fake, clip):
    async with link_go_live(fake, clip) as (_, _, session):
        await fake.wait_for(lambda: len(session.video_frames()) >= 5, what="frames")
    player, python = _json_ops(session), python_engine("go_live")
    assert sorted(player) == sorted(python) == ["0", "1", "12", "5"]
    for op in python:
        assert player[op] == python[op], f"op {op}"


async def test_in_a_voice_channel_the_player_identifies_as_the_python_engine_did(
    fake, clip
):
    """Speaking (op 5) is left out: Python said 2 (soundshare) on a voice channel, which
    straw-voice's NOTES.md lists as a suspected defect; the player says 1 (microphone).
    The Python side asked for "auto", as the app's `open_audio` did: every codec offered."""
    async with link_voice_audio(fake, clip) as (_, _, session):
        await fake.wait_for(lambda: len(session.audio_frames()) >= 5, what="audio")
    player, python = _json_ops(session), python_engine("voice")
    for op in ("0", "1"):
        assert player[op] == python[op], f"op {op}"
