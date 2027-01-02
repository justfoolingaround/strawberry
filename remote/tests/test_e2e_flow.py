"""End to end: the real client against a fake Discord, judged by a viewer.

Each test is a scenario a human used to check by joining a channel and
watching: does it connect, is the picture decodable, is it encrypted end to
end, do audio and video stay together. The fake plays Discord's three
endpoints and a real second DAVE member, so the assertions are about what a
viewer actually received.

Many scenarios are the same join/stream/leave flow judged on a different
property, so `viewed` runs a flow once per configuration and caches what the
viewer recorded; the focused tests then assert on that record. A test never
depends on another: whichever needs a configuration first runs it.
"""

import asyncio
import threading
from dataclasses import dataclass
from itertools import pairwise

import pytest
from strawberry_cord_testing.decode import decode_opus, decode_video
from strawberry_cord_testing.fake_discord import (
    AES,
    XCHACHA,
    FakeDiscord,
    VoiceSession,
)

from strawberry_remote.core.signaling.gateway import DiscordGateway

from .support.client import NEEDS_AES, go_live, voice_audio

pytestmark = pytest.mark.usefixtures("fast_time")

CODECS = ["H264", "H265", "VP8", "VP9", "AV1"]


@dataclass(frozen=True)
class Run:
    """What a viewer recorded over a whole stream, taken after it ended."""

    session: VoiceSession
    stream_events: list[tuple[str, object]]
    stream_left_behind: bool


_RUNS: dict[tuple[str, tuple[tuple[str, object], ...]], Run] = {}


async def viewed(clip, codec: str = "H264", **fake_options: object) -> Run:
    """Stream `clip` once per configuration until a viewer has 40 video and 25
    audio frames, leave, and return the record."""
    key = (codec, tuple(sorted(fake_options.items())))
    if key not in _RUNS:
        with pytest.MonkeyPatch.context() as patch:
            async with FakeDiscord(**fake_options) as fake:
                patch.setattr(DiscordGateway, "DISCORD_API_ENDPOINT", fake.api_endpoint)
                async with go_live(fake, clip, codec=codec) as (_, _, session):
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


@pytest.mark.parametrize("codec", CODECS)
async def test_every_codec_reaches_a_viewer_decodable(clip, codec):
    session = (await viewed(clip, codec)).session

    assert session.codec == codec
    assert session.undecryptable == 0, "viewer could not authenticate the transport"
    assert all(f.encrypted for f in session.video_frames()), "video was not E2EE"

    pictures = decode_video(codec, session.video_frames())
    assert len(pictures) >= 0.8 * len(session.video_frames()), "viewer lost frames"
    assert (pictures[0].width, pictures[0].height) == (320, 240)


async def test_vp9_descriptor_describes_the_plain_frame(clip):
    """P is read from the frame before DAVE; the SS block is on every packet.

    The wire frame is ciphertext, so a descriptor derived from it is noise:
    receivers then see key frames that are not and delta frames with no
    reference.
    """
    session = (await viewed(clip, "VP9")).session
    assert len(session.video_frames()) >= 20
    assert session.descriptor_failures == []


@pytest.mark.parametrize("mode", [pytest.param(AES, marks=NEEDS_AES), XCHACHA])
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


@pytest.mark.real_time
async def test_frames_are_delivered_in_real_time(fake, clip):
    """30 fps video must arrive at ~30 fps, not as a burst and not slowly."""
    async with go_live(fake, clip) as (_, _, session):
        await fake.wait_for(lambda: len(session.video_frames()) >= 60, what="60 frames")
    video = session.video_frames()
    elapsed = video[-1].arrived - video[0].arrived
    rate = (len(video) - 1) / elapsed
    assert 24 <= rate <= 36, f"{rate:.1f} fps delivered for a 30 fps clip"


async def test_audio_only_in_a_voice_channel(fake, clip):
    async with voice_audio(fake, clip) as (_, _, session):
        await fake.wait_for(lambda: len(session.audio_frames()) >= 25, what="audio")
    assert session.kind == "voice"
    assert not session.video_frames()
    assert session.video_ssrc not in session.stats
    assert session.undecryptable == 0


async def test_keyframe_request_is_answered(fake, clip):
    async with go_live(fake, clip) as (_, _, session):
        await fake.wait_for(lambda: len(session.video_frames()) >= 10, what="frames")
        before = len(session.video_frames())
        session.send_pli()
        await fake.wait_for(
            lambda: len(session.video_frames()) > before + 1, what="frames after PLI"
        )


@pytest.mark.parametrize("rtx", [True, False], ids=["rtx-on", "rtx-off"])
async def test_a_nack_is_answered_with_a_retransmission_only_when_rtx_is_on(
    fake, clip, rtx
):
    async with go_live(fake, clip, rtx=rtx) as (_, _, session):
        await fake.wait_for(lambda: len(session.video_frames()) >= 10, what="frames")
        lost = session.video_frames()[3].first_sequence
        session.send_nack([lost])
        if rtx:
            await fake.wait_for(lambda: session.rtx_packets, what="a retransmission")
        else:
            await fake.wait_for(
                lambda: len(session.video_frames()) >= 25, what="frames"
            )
    if rtx:
        packet = session.rtx_packets[0]
        assert packet.ssrc == session.rtx_ssrc
        assert int.from_bytes(packet.payload[:2], "big") == lost
    else:
        assert not session.rtx_packets


async def test_pause_holds_the_stream_and_resume_continues_it(fake, clip):
    pause = threading.Event()
    async with go_live(fake, clip, pause_event=pause) as (_, _, session):
        await fake.wait_for(lambda: len(session.video_frames()) >= 10, what="frames")
        pause.set()
        await asyncio.sleep(0.4)
        held = len(session.video_frames())
        await asyncio.sleep(0.6)
        assert len(session.video_frames()) - held <= 1, (
            "frames kept flowing while paused"
        )
        pause.clear()
        await fake.wait_for(
            lambda: len(session.video_frames()) > held + 5, what="resume"
        )
