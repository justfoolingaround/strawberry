"""Transport cipher negotiation, against a server with opinions."""

import dataclasses
import time
from contextlib import asynccontextmanager

import pytest
from strawberry_cord_testing.decode import decode_video
from strawberry_cord_testing.fake_discord import AES, XCHACHA, FakeDiscord

from strawberry_remote.core.signaling.gateway import DiscordGateway
from strawberry_remote.core.transport import StreamConnection, base_connection

from .support.client import NEEDS_AES, go_live


def hide_aes(monkeypatch):
    """A machine whose libsodium cannot do AES-GCM."""
    mode = base_connection.ENCRYPTION_MODES[AES]
    monkeypatch.setitem(
        base_connection.ENCRYPTION_MODES,
        AES,
        dataclasses.replace(mode, available=lambda: False),
    )


@asynccontextmanager
async def serve(monkeypatch, **kwargs):
    async with FakeDiscord(**kwargs) as fake:
        monkeypatch.setattr(DiscordGateway, "DISCORD_API_ENDPOINT", fake.api_endpoint)
        yield fake


async def test_aes_is_not_advertised_where_it_cannot_run(monkeypatch, clip):
    hide_aes(monkeypatch)
    async with serve(monkeypatch, modes=(AES, XCHACHA)) as fake:
        async with go_live(fake, clip) as (_, conn, session):
            await fake.wait_for(lambda: len(session.video_frames()) >= 8, what="frames")
        assert session.mode == XCHACHA, "the cipher we cannot run must not be chosen"
        assert session.select_protocol["data"]["mode"] == XCHACHA
        assert session.undecryptable == 0
        assert len(decode_video("H264", session.video_frames())) >= 6


@pytest.mark.parametrize(
    ("aes_available", "server", "error", "message"),
    [
        pytest.param(
            False,
            {"modes": (AES,)},
            ValueError,
            "no mode we support",
            id="only-what-we-cannot-run",
        ),
        pytest.param(
            True,
            {"select_mode": "aead_made_up_rtpsize"},
            RuntimeError,
            "unsupported transport mode",
            id="unknown-mode-chosen",
        ),
    ],
)
async def test_an_unusable_cipher_fails_fast(
    monkeypatch, clip, aes_available, server, error, message
):
    if not aes_available:
        hide_aes(monkeypatch)
    closed: list[StreamConnection] = []
    close = StreamConnection.close

    async def counted(self: StreamConnection) -> None:
        closed.append(self)
        await close(self)

    monkeypatch.setattr(StreamConnection, "close", counted)
    async with serve(monkeypatch, **server) as fake:
        started = time.monotonic()
        with pytest.raises(error, match=message):
            async with go_live(fake, clip):
                pass
        assert time.monotonic() - started < 5, "it waited out the handshake timeout"
    # The bug this catches: only the socket was closed; the connection's UDP
    # transport, pacer and tasks were left running.
    assert closed, "the half-made connection was closed whole"


@NEEDS_AES
async def test_a_server_choosing_a_different_supported_mode_is_followed(
    monkeypatch, clip
):
    async with serve(monkeypatch, modes=(AES, XCHACHA), select_mode=XCHACHA) as fake:
        async with go_live(fake, clip) as (_, conn, session):
            await fake.wait_for(lambda: len(session.video_frames()) >= 8, what="frames")
            assert conn.transport_mode == XCHACHA
            assert conn.encryption_mode == XCHACHA
        assert session.select_protocol["data"]["mode"] == AES
        assert session.undecryptable == 0
