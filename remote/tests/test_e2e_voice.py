"""The voice websocket as a long-lived thing: resume, loss, zombies.

Media does not travel over the voice websocket - SSRCs, keys and the UDP socket
all outlive it - so dropping it must not interrupt the stream. A session the
server has ended is a different matter: that is surfaced, not retried.
"""

import asyncio

import pytest

from strawberry_remote.core.transport import stream_connection

from .support.client import go_live


@pytest.fixture(autouse=True)
def quick_resumes(monkeypatch):
    monkeypatch.setattr(stream_connection, "RESUME_DELAY", 0.05)


@pytest.mark.parametrize("code", [4015, 1001])
async def test_a_dropped_voice_websocket_is_resumed_with_media_and_heartbeats_intact(
    fake, clip, code
):
    async with go_live(fake, clip) as (_, conn, session):
        await fake.wait_for(lambda: len(session.video_frames()) >= 10, what="frames")
        ssrc, key = session.ssrc, session.key
        await session.close_ws(code)

        await fake.wait_for(lambda: session.resumes, timeout=10, what="a RESUME")
        resume = session.resumes[0]
        assert resume["session_id"] == session.identify["session_id"]
        assert resume["server_id"] == session.identify["server_id"]
        assert resume["token"] == session.identify["token"]
        assert "seq_ack" in resume

        before = len(session.video_frames())
        await fake.wait_for(
            lambda: len(session.video_frames()) > before + 10,
            what="media after the resume",
        )
        assert conn.resumes == 1
        assert not conn.lost.is_set()
        assert (session.ssrc, session.key) == (ssrc, key), "a resume keeps the session"
        assert session.stats[session.video_ssrc].gaps == 0

        mark = len(session.heartbeats)
        await fake.wait_for(
            lambda: len(session.heartbeats) > mark, what="heartbeats again"
        )


@pytest.mark.parametrize("code", [4014, 4006, 4009, 4004])
async def test_an_ended_voice_session_is_reported_not_retried(fake, clip, code):
    async with go_live(fake, clip) as (_, conn, session):
        await fake.wait_for(lambda: len(session.video_frames()) >= 5, what="frames")
        await session.close_ws(code)
        await asyncio.wait_for(conn.lost.wait(), 5)
        assert conn.lost_code == code
        await asyncio.sleep(0.3)
        assert not session.resumes, "a session the server ended must not be resumed"


async def test_a_silent_voice_peer_is_detected_and_resumed(fake, clip):
    async with go_live(fake, clip) as (_, conn, session):
        await fake.wait_for(lambda: len(session.heartbeats) >= 1, what="a heartbeat")
        fake.ack_voice_heartbeats = False
        await fake.wait_for(lambda: session.resumes, timeout=10, what="a RESUME")
        fake.ack_voice_heartbeats = True
        assert not conn.lost.is_set()


async def test_websocket_sends_during_a_resume_are_held_not_dropped(fake, clip):
    async with go_live(fake, clip) as (_, conn, session):
        await fake.wait_for(lambda: len(session.video_frames()) >= 5, what="frames")
        await session.close_ws(4015)
        await asyncio.sleep(0)
        await conn.set_speaking(True)
        await fake.wait_for(lambda: session.resumes, timeout=10, what="a RESUME")
        await fake.wait_for(
            lambda: sum(1 for op, _ in session.ops if op == 5) >= 2,
            what="the speaking update to land",
        )


async def test_resumes_discord_never_confirms_end_the_session(fake, clip):
    """The bug this catches: a resume counted once it was sent, so a server that
    took each RESUME and hung up kept the client resuming forever."""
    async with go_live(fake, clip) as (_, conn, session):
        await fake.wait_for(lambda: len(session.video_frames()) >= 5, what="frames")
        fake.drop_resumes = True
        await session.close_ws(1001)
        await asyncio.wait_for(conn.lost.wait(), 10)
        assert len(session.resumes) == stream_connection.UNCONFIRMED_RESUMES


async def test_a_confirmed_resume_clears_the_count(fake, clip):
    async with go_live(fake, clip) as (_, conn, session):
        await fake.wait_for(lambda: len(session.video_frames()) >= 5, what="frames")
        for n in range(1, stream_connection.UNCONFIRMED_RESUMES + 2):
            await session.close_ws(1001)
            await fake.wait_for(
                lambda n=n: len(session.resumes) == n and conn.resumes == n,
                timeout=10,
                what="a resume",
            )
            await asyncio.sleep(0.2)
        assert not conn.lost.is_set(), "each resume was confirmed"
