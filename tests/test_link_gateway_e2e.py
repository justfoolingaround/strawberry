"""The gateway connection, as a long-lived thing: heartbeats, resume, loss.

A stream is minutes to hours long and the network under it is not reliable, so
the gateway has to survive a dropped socket, a dead peer, and a server that
says "reconnect" - without the caller noticing, and without losing a request
sent while it happened.
"""

import asyncio
import contextlib
import gc
from dataclasses import dataclass

import aiohttp
import pytest
from strawberry_link import gateway as gateway_module
from strawberry_link.gateway import (
    DiscordGateway,
    GatewayClosed,
    SessionLost,
    StreamUnavailable,
    VoiceUnavailable,
    create_gateway_connection,
)
from strawberry_link.gateway_types import VoiceConnection


@pytest.fixture(autouse=True)
def quick_reconnects(monkeypatch):
    monkeypatch.setattr(gateway_module, "RECONNECT_DELAY", 0.05)
    monkeypatch.setattr(gateway_module, "INVALID_SESSION_DELAY", (0.0, 0.01))


@dataclass
class Link:
    session: aiohttp.ClientSession
    cm: object
    gateway: DiscordGateway
    closed: bool = False

    async def join(self, fake) -> VoiceConnection:
        return await self.gateway.join_voice_channel(
            fake.channel_id, fake.guild_id, "fake-region"
        )

    @contextlib.asynccontextmanager
    async def stream(self, fake):
        """A Go Live stream, asked of Discord and deleted after, as Straw Link does."""
        server = await self.gateway.request_stream(await self.join(fake), "fake-region")
        try:
            yield server
        finally:
            await self.gateway.delete_stream(server.stream_key)

    async def close(self) -> None:
        if not self.closed:
            self.closed = True
            await self.cm.__aexit__(None, None, None)
            await self.session.close()


@pytest.fixture
async def link(fake):
    """A connected, READY gateway; closed again whatever the test did."""
    session = aiohttp.ClientSession()
    cm = create_gateway_connection(session, fake.token)
    gateway = await cm.__aenter__()
    await gateway.fetch_ready_state()
    opened = Link(session, cm, gateway)
    yield opened
    await opened.close()


async def test_heartbeats_report_the_last_dispatch_sequence(fake, link):
    server = fake.gateways[0]
    await fake.wait_for(lambda: len(server.heartbeats) >= 2, what="two heartbeats")
    assert server.heartbeats[-1] == server.sequence
    assert server.heartbeats[-1] not in (None, 1337)


async def test_a_silent_peer_is_detected_and_the_session_resumed(fake, link):
    server = fake.gateways[0]
    fake.ack_heartbeats = False
    await fake.wait_for(lambda: link.gateway.reconnects >= 1, what="a reconnect")
    fake.ack_heartbeats = True
    await fake.wait_for(lambda: server.resumes, what="a RESUME")
    resume = server.resumes[0]
    assert resume["session_id"] == server.session_id
    assert resume["seq"] == server.sequence or resume["seq"] >= 1
    assert len(fake.gateways) == 1, "a resume must not start a second session"
    assert not link.gateway.ws_handler_task.done()


@pytest.mark.parametrize("how", ["close-4000", "reconnect-op"])
async def test_a_dropped_or_recycled_socket_is_resumed(fake, link, how):
    server = fake.gateways[0]
    if how == "close-4000":
        await server.drop(4000)
    else:
        await server.send_reconnect()
    await fake.wait_for(lambda: server.resumes, what="a RESUME")
    assert len(fake.gateways) == 1
    await fake.wait_for(lambda: link.gateway._connected.is_set(), what="reconnected")
    await link.join(fake)


async def test_events_missed_while_disconnected_are_replayed(fake, link):
    server = fake.gateways[0]
    seen_before = link.gateway.sequence
    await server.drop(4000)
    await server.dispatch("GUILD_UPDATE", {"id": "1"})
    await fake.wait_for(lambda: server.resumes, what="a RESUME")
    await fake.wait_for(
        lambda: link.gateway.sequence == server.sequence, what="sequence caught up"
    )
    assert link.gateway.sequence > seen_before


async def test_a_request_sent_during_a_reconnect_is_not_lost(fake, link):
    await fake.gateways[0].drop(4000)
    voice = await asyncio.wait_for(link.join(fake), 10)
    assert voice.state.channel_id == fake.channel_id


@pytest.mark.parametrize("code", [4007, 4009])
async def test_an_ended_session_identifies_afresh_and_fails_its_waiters(
    fake, link, code
):
    server = fake.gateways[0]
    pending = link.gateway.wait_for("STREAM_CREATE")
    await server.drop(code)
    with pytest.raises(SessionLost):
        await asyncio.wait_for(pending, 10)
    await fake.wait_for(lambda: len(fake.gateways) == 2, what="a new session")
    assert not server.resumes, "a dead session must not be resumed"
    ready = await link.gateway.fetch_ready_state()
    assert ready["session_id"] == fake.gateways[1].session_id


async def test_invalid_session_not_resumable_starts_a_new_one(fake, link):
    await fake.gateways[0].send_invalid_session(False)
    await fake.wait_for(lambda: len(fake.gateways) == 2, what="a new session")


async def test_a_fatal_close_code_ends_the_gateway_for_good(fake, link):
    pending = link.gateway.wait_for("STREAM_CREATE")
    await fake.gateways[0].drop(4004)
    with pytest.raises(GatewayClosed) as raised:
        await asyncio.wait_for(link.gateway.wait(), 5)
    assert raised.value.code == 4004
    with pytest.raises(GatewayClosed):
        await pending
    assert fake.gateway_connections == 1, "a fatal code must not be retried"


async def test_a_request_on_a_gateway_closed_for_good_fails_at_once(fake, link):
    await fake.gateways[0].drop(4004)
    with pytest.raises(GatewayClosed) as raised:
        await asyncio.wait_for(link.join(fake), 5)
    assert raised.value.code == 4004


async def test_a_channel_discord_does_not_let_us_into_is_given_up_on(
    fake, link, monkeypatch
):
    monkeypatch.setattr(gateway_module, "JOIN_WAIT_SECONDS", 0.3)
    with pytest.raises(VoiceUnavailable, match="404"):
        fake.hidden_channels.add("404")
        await asyncio.wait_for(link.gateway.join_voice_channel("404"), 5)


async def test_closing_the_context_stops_the_reconnect_loop(fake, link):
    await link.close()
    assert link.gateway.ws_handler_task.done()
    assert fake.gateway_connections == 1
    assert DiscordGateway.DISCORD_API_ENDPOINT == fake.api_endpoint


async def test_a_lost_stream_request_is_asked_again_and_not_waited_on_forever(
    fake, link, monkeypatch
):
    monkeypatch.setattr(gateway_module, "STREAM_CREATE_WAIT_SECONDS", 0.5)
    fake.ignore_stream_creates = 1
    async with link.stream(fake):
        await asyncio.sleep(0.3)
    kinds = [k for k, _ in fake.stream_events]
    assert kinds.count("ignored") == 1 and kinds.count("create") == 1


async def test_a_lost_stream_request_leaves_no_unread_failure_behind(
    fake, link, monkeypatch
):
    """The abandoned wait for Discord's answer was left holding a cancellation no
    one read: asyncio logged it as an ERROR on a Pi, though the retry worked."""
    monkeypatch.setattr(gateway_module, "STREAM_CREATE_WAIT_SECONDS", 0.5)
    fake.ignore_stream_creates = 1
    loop = asyncio.get_running_loop()
    reported: list[str] = []
    loop.set_exception_handler(lambda _, context: reported.append(context["message"]))
    try:
        async with link.stream(fake):
            await asyncio.sleep(0.3)
        _ = gc.collect()
        await asyncio.sleep(0)
    finally:
        loop.set_exception_handler(None)
    assert reported == []


async def test_a_stream_that_never_starts_fails_with_a_reason(fake, link, monkeypatch):
    monkeypatch.setattr(gateway_module, "STREAM_CREATE_WAIT_SECONDS", 0.3)
    fake.ignore_stream_creates = 99
    with pytest.raises(StreamUnavailable):
        async with link.stream(fake):
            pass


async def test_a_stream_is_made_again_only_after_the_old_one_is_gone(fake, link):
    fake.stream_delete_delay = 0.4
    for _ in range(2):
        async with link.stream(fake):
            await asyncio.sleep(0.2)
    kinds = [k for k, _ in fake.stream_events if k != "paused"]
    assert kinds[:4] == ["create", "delete", "delete-ack", "create"]
