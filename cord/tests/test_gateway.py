"""The gateway's dispatch subscriptions and token handling.

`create_stream` waits for STREAM_CREATE and STREAM_SERVER_UPDATE through one
typed future per subscription, resolved by assignment. The earlier design (a
closure per wait, appended to a bare list and removing itself on a match)
leaked when its caller was cancelled, hung when the socket died first, and
collapsed identical predicates. These tests pin the replacement down: a
subscription fires once on its own dispatch type, is always collected, and is
failed rather than left hanging when the socket dies.
"""

import asyncio
from contextlib import suppress

import pytest

from strawberry_cord.discord import Discord
from strawberry_cord.gateway import DiscordGateway, InvalidToken, user_id_of


class FakeWS:
    """Just enough websocket for the gateway to be constructed."""

    closed = False

    def __aiter__(self):
        return self

    async def __anext__(self):
        await asyncio.sleep(3600)
        raise StopAsyncIteration

    async def send_json(self, *args):
        pass

    async def close(self):
        self.closed = True


class Message:
    def __init__(self, data):
        self._data = data

    def json(self):
        return self._data


@pytest.fixture
async def gw():
    gateway = DiscordGateway(FakeWS(), user_id="1")
    yield gateway
    gateway.ws_handler_task.cancel()


async def test_a_gateway_dropped_before_its_reader_ever_ran_ends_cleanly():
    gateway = DiscordGateway(FakeWS(), user_id="1")
    gateway.ws_handler_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await gateway.ws_handler_task
    assert not gateway._waiters


async def test_a_dispatch_resolves_only_the_subscriptions_of_its_type(gw):
    wanted = gw.wait_for("STREAM_SERVER_UPDATE")
    own = gw.wait_for("STREAM_CREATE")
    twin = gw.wait_for("STREAM_CREATE")
    assert isinstance(own, asyncio.Future)
    gw._resolve_waiters("STREAM_CREATE", {"t": "STREAM_CREATE", "d": {"a": 1}})
    assert (await own)["d"] == {"a": 1}
    assert (await twin)["d"] == {"a": 1}, "two waits on one type must both fire"
    assert not wanted.done(), "a non-matching dispatch woke the wrong waiter"


async def test_gather_delivers_both_regardless_of_arrival_order(gw):
    """The shape create_stream actually uses."""
    waiting = asyncio.gather(
        gw.wait_for("STREAM_CREATE"), gw.wait_for("STREAM_SERVER_UPDATE")
    )
    await asyncio.sleep(0)
    gw._resolve_waiters("STREAM_SERVER_UPDATE", {"t": "STREAM_SERVER_UPDATE"})
    gw._resolve_waiters("STREAM_CREATE", {"t": "STREAM_CREATE"})
    create, update = await waiting
    assert create["t"] == "STREAM_CREATE"
    assert update["t"] == "STREAM_SERVER_UPDATE"


async def test_a_consumed_subscription_is_dropped_not_refired(gw):
    waiter = gw.wait_for("STREAM_CREATE")
    gw._resolve_waiters("STREAM_CREATE", {"first": True})
    gw._resolve_waiters("STREAM_CREATE", {"first": False})
    assert (await waiter)["first"] is True
    assert not gw._waiters, "a consumed subscription was left behind"


async def test_a_cancelled_subscription_is_collected_not_leaked(gw):
    task = asyncio.ensure_future(gw.wait_for("STREAM_CREATE"))
    await asyncio.sleep(0)
    assert len(gw._waiters) == 1
    task.cancel()
    with suppress(asyncio.CancelledError):
        await task
    gw._resolve_waiters("STREAM_CREATE", {"t": "STREAM_CREATE"})
    assert not gw._waiters, "a cancelled subscription was left behind"


async def test_a_disconnect_fails_pending_subscriptions_instead_of_hanging(gw):
    waiter = gw.wait_for("STREAM_CREATE")
    gw._cancel_waiters(ConnectionResetError("socket closed"))
    with pytest.raises(ConnectionResetError, match="socket closed"):
        await waiter
    assert not gw._waiters


async def test_messages_that_match_no_subscription_are_harmless(gw):
    """A HEARTBEAT_ACK carries no `t`, and nobody may be waiting at all."""
    await gw._handle_message(Message({"op": 0, "t": "STREAM_CREATE", "d": {}}))
    waiter = gw.wait_for("STREAM_CREATE")
    await gw._handle_message(Message({"op": 11, "d": 1337}))
    assert not waiter.done(), "a non-dispatch opcode woke a waiter"


def test_the_user_id_comes_out_of_the_first_part_of_the_token():
    assert user_id_of("MTIzNDU2Nzg5MDEyMzQ1Njc4.GxYz.abcdef") == "123456789012345678"


@pytest.mark.parametrize(
    "token",
    ["", "nodots", "dummy.token.value", "!!!.a.b", "YWJj.x.y"],
    ids=["empty", "no-dots", "not-base64-id", "bad-base64", "not-a-snowflake"],
)
def test_a_token_that_holds_no_user_id_is_rejected(token):
    with pytest.raises(InvalidToken):
        user_id_of(token)


async def test_a_bad_token_closes_what_it_opened_and_says_why():
    client = Discord("dummy.token.value")
    with pytest.raises(InvalidToken, match="Discord user token"):
        await client.__aenter__()
    assert client.session is not None and client.session.closed
    assert "dummy" not in repr(client.token)


def voice_state(user_id: str, session_id: str) -> dict:
    return {
        "user_id": user_id,
        "channel_id": "20",
        "guild_id": "10",
        "session_id": session_id,
        "self_video": False,
        "self_mute": False,
        "self_deaf": True,
    }


async def test_someone_else_in_the_channel_does_not_become_our_voice_state(gw):
    joining = asyncio.ensure_future(gw.join_voice_channel("20", "10"))
    await asyncio.sleep(0)
    await gw._handle_message(
        Message({"op": 0, "t": "VOICE_STATE_UPDATE", "d": voice_state("1", "ours")})
    )
    await gw._handle_message(
        Message({"op": 0, "t": "VOICE_STATE_UPDATE", "d": voice_state("2", "theirs")})
    )
    await gw._handle_message(
        Message(
            {
                "op": 0,
                "t": "VOICE_SERVER_UPDATE",
                "d": {"token": "t", "guild_id": "10", "endpoint": "voice.test"},
            }
        )
    )
    voice = await asyncio.wait_for(joining, 5)
    assert (voice.state.user_id, voice.state.session_id) == ("1", "ours")
    assert voice.server.endpoint == "voice.test"
    assert "ours" not in repr(voice) and "'t'" not in repr(voice)
