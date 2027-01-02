"""The web UI end to end: channels, calls, switching, and resuming a session."""

from __future__ import annotations

import asyncio
import contextlib

import httpx
import pytest

from strawberry_remote.common.logs import is_private, set_private
from strawberry_remote.core.facade import Strawberry
from strawberry_remote.library.files import MediaFolder
from strawberry_remote.player.controller import Controller
from strawberry_remote.resume.ledger import Ledger
from strawberry_remote.resume.records import SavedChannel, SavedItem
from strawberry_remote.web.app import create_app
from strawberry_remote.web.auth import Authenticator

from .support.webui import LIGHT, PASSWORD, join, until

SETTLE = 1.5

pytestmark = pytest.mark.usefixtures("fast_time")


@contextlib.asynccontextmanager
async def started(fake, library, ledger):
    """One run of the web server, as after a restart: a new controller on the
    same ledger."""
    controller = Controller(
        lambda: Strawberry(fake.token), MediaFolder(library), ledger=ledger
    )
    controller.settings = LIGHT.model_copy()
    app = create_app(controller, Authenticator(PASSWORD), start_controller=False)
    await controller.start()
    await controller.wait_ready(10)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://t") as http:
        assert (
            await http.post("/api/login", json={"password": PASSWORD})
        ).status_code == 204
        yield http, controller
    await controller.close()


async def _stopped_mid_song(fake, library, path):
    """A session that played `long.mp4` for a few seconds, with `first.mp4`
    waiting, and then the server went away."""
    async with started(fake, library, Ledger(path)) as (http, controller):
        await join(http, fake)
        await http.post("/api/queue", json={"file": "long.mp4"})
        await http.post("/api/queue", json={"file": "first.mp4"})
        await until(lambda: controller.state().position > 3.0, "to be a while in")
        return controller.state().position


DM_CHANNEL = "900000000000000001"


async def test_a_reset_discord_session_drops_the_join_and_says_so(web, fake):
    http, controller = web
    await join(http, fake)
    await http.post("/api/queue", json={"file": "long.mp4"})
    await until(lambda: controller.state().status == "playing", "playing")
    notices = controller.subscribe()
    await fake.gateways[-1].send_invalid_session(resumable=False)
    await until(lambda: controller.state().channel is None, "the join to be dropped")
    await until(lambda: controller.state().status == "idle", "playback to wind down")
    seen = []
    while not notices.empty():
        seen.append(notices.get_nowait())
    assert any(m["type"] == "notice" and "join" in m["message"] for m in seen)
    await until(lambda: controller.state().ready, "the gateway to come back")
    await join(http, fake)
    assert controller.state().channel is not None


async def test_a_reset_session_closes_an_idle_stream_too(web, fake):
    """The bug this catches: an idle stream kept open outlived the session it
    rode on, and the remote went on saying it was live."""
    http, controller = web
    controller.settings = controller.settings.model_copy(update={"keep_open": True})
    await join(http, fake)
    await http.post("/api/queue", json={"file": "first.mp4"})
    await until(lambda: controller.state().live, "going live")
    await until(lambda: controller.state().status == "idle", "the item to end")
    assert controller.state().live, "kept open, idle"
    await fake.gateways[-1].send_invalid_session(resumable=False)
    await until(lambda: controller.state().channel is None, "the join to be dropped")
    await until(lambda: not controller.state().live, "the stream closed with it")
    assert controller._stages.stage is None


async def test_joining_a_dm_is_a_call_without_a_guild(web, fake):
    http, controller = web
    reply = await http.post(
        "/api/voice/join", json={"channel_id": "900000000000000001"}
    )
    assert reply.status_code == 200, reply.text
    channel = reply.json()["channel"]
    assert channel["guild_id"] is None
    assert channel["channel_name"] == "Alice"
    assert channel["guild_name"] == "Direct message"
    update = fake.voice_state_updates[-1]
    assert update["guild_id"] is None and update["channel_id"] == "900000000000000001"
    await http.post("/api/queue", json={"file": "long.mp4"})
    await until(
        lambda: controller.state().status == "playing",
        "playing in the call",
        timeout=30,
    )
    creates = [d for k, d in fake.stream_events if k == "create"]
    assert creates and creates[0]["type"] == "call"
    assert creates[0]["guild_id"] is None
    leave = await http.post("/api/voice/leave")
    assert leave.json()["channel"] is None
    await until(
        lambda: fake.voice_state_updates[-1]["channel_id"] is None,
        "Discord to be told we left",
    )


async def test_group_chats_are_listed_and_joined_but_only_if_they_are_calls(web):
    http, _ = web
    direct = (await http.get("/api/directory")).json()["direct"]
    assert [d["id"] for d in direct] == [
        "900000000000000002",
        "900000000000000001",
        "900000000000000003",
    ], "most recent first"
    names = {d["id"]: d for d in direct}
    assert names["900000000000000001"]["name"] == "Alice"
    assert names["900000000000000001"]["group"] is False
    assert names["900000000000000002"]["name"] == "bob, Carol"
    assert names["900000000000000002"]["group"] is True
    assert names["900000000000000003"]["name"] == "Movie night"
    reply = await http.post(
        "/api/voice/join", json={"channel_id": "900000000000000003"}
    )
    assert reply.json()["channel"]["guild_name"] == "Group chat"
    assert reply.json()["channel"]["channel_name"] == "Movie night"
    refused = await http.post(
        "/api/voice/join", json={"channel_id": "900000000000000004"}
    )
    assert refused.status_code == 404


async def test_a_restart_carries_on_where_it_stopped_if_someone_is_still_there(
    fake, library, tmp_path
):
    path = tmp_path / "ledger.sqlite3"
    reached = await _stopped_mid_song(fake, library, path)
    fake.voice_states = [{"channel_id": fake.channel_id, "user_id": "555"}]
    async with started(fake, library, Ledger(path)) as (http, controller):
        await until(
            lambda: (
                controller.state().channel is not None
                and controller.state().status == "playing"
                and controller.state().current is not None
            ),
            "the old session to be picked up",
            timeout=40,
        )
        state = controller.state()
        assert state.channel.channel_id == fake.channel_id
        assert state.current.title == "long"
        assert 1.0 <= state.position <= reached + 3
        assert [i.title for i in state.queue] == ["first"]
        assert state.resume is None


@pytest.mark.parametrize("voice_states", [[], None], ids=["empty", "unknown"])
async def test_without_anyone_there_the_old_session_is_offered_not_joined(
    fake, library, tmp_path, voice_states
):
    path = tmp_path / "ledger.sqlite3"
    await _stopped_mid_song(fake, library, path)
    fake.voice_states = voice_states
    async with started(fake, library, Ledger(path)) as (http, controller):
        await until(
            lambda: controller._book.resumable is not None, "the offer to be made"
        )
        await asyncio.sleep(SETTLE)
        state = controller.state()
        assert state.channel is None and controller._voice is None
        assert state.resume is not None
        assert state.resume.title == "long" and state.resume.queued == 2
        assert state.resume.position > 1.0
        assert state.resume.channel.startswith("Fake Guild")
        reply = await http.post("/api/session/resume")
        assert reply.status_code == 200
        await until(
            lambda: controller.state().status == "playing", "it to carry on", 40
        )
        assert controller.state().current.title == "long"
        assert controller.state().resume is None
        assert (await http.post("/api/session/resume")).status_code == 404


async def test_leaving_on_purpose_is_not_offered_again(fake, library, tmp_path):
    path = tmp_path / "ledger.sqlite3"
    async with started(fake, library, Ledger(path)) as (http, controller):
        await join(http, fake)
        await http.post("/api/queue", json={"file": "long.mp4"})
        await until(lambda: controller.state().position > 1.0, "playing")
        assert (await http.post("/api/voice/leave")).status_code == 200
    fake.voice_states = [{"channel_id": fake.channel_id, "user_id": "555"}]
    async with started(fake, library, Ledger(path)) as (http, controller):
        await asyncio.sleep(SETTLE)
        assert controller.state().channel is None
        assert controller.state().resume is None


async def test_a_channel_that_is_gone_is_not_offered(fake, library, tmp_path):
    path = tmp_path / "ledger.sqlite3"
    ledger = Ledger(path)
    ledger.joined(
        SavedChannel(
            channel_id="424242", guild_id="1", guild_name="Gone", channel_name="deleted"
        )
    )
    async with started(fake, library, Ledger(path)) as (_, controller):
        await asyncio.sleep(SETTLE)
        assert controller.state().resume is None and controller.state().channel is None


async def test_what_was_played_is_reported_with_how_each_ended(fake, library, tmp_path):
    ledger = Ledger(tmp_path / "ledger.sqlite3")
    async with started(fake, library, ledger) as (http, controller):
        assert (await http.get("/api/history")).json() == []
        await join(http, fake)
        await http.post("/api/queue", json={"file": "long.mp4"})
        await until(lambda: controller.state().position > 1.0, "playing")
        await http.post("/api/player/skip")
        await http.post("/api/queue", json={"file": "first.mp4"})
        await until(
            lambda: (
                len(ledger.history()) == 2 and ledger.history()[0].reason is not None
            ),
            "both to be recorded",
            timeout=40,
        )
        rows = (await http.get("/api/history")).json()
    assert [r["title"] for r in rows] == ["first", "long"]
    assert rows[1]["reason"] == "skipped" and 0.5 < rows[1]["seconds"] < 8
    assert rows[0]["reason"] == "finished" and rows[0]["seconds"] > 1.5
    assert rows[0]["channel"].startswith("Fake Guild")
    assert rows[0]["kind"] == "file" and rows[0]["detail"].endswith("first.mp4")
    assert rows[0]["source"] == "first.mp4", "what to queue again"


async def test_a_paused_player_with_its_settings_comes_back_as_it_was(
    fake, library, tmp_path
):
    path = tmp_path / "ledger.sqlite3"
    chosen = {"resolution": "360p", "fps": 15, "profile": "fast"}
    async with started(fake, library, Ledger(path)) as (http, controller):
        await http.post("/api/settings", json=chosen)
        await join(http, fake)
        await http.post("/api/queue", json={"file": "long.mp4"})
        await http.post("/api/queue", json={"file": "shows/second.mp4"})
        await until(lambda: controller.state().position > 3.0, "to be a while in")
        await http.post("/api/player/pause")
        held = controller.state().position
        assert controller.state().status == "paused"
    fake.voice_states = [{"channel_id": fake.channel_id, "user_id": "555"}]
    async with started(fake, library, Ledger(path)) as (http, controller):
        await until(
            lambda: (
                controller.state().status == "paused"
                and controller.state().current is not None
            ),
            "it to come back paused",
            timeout=40,
        )
        state = controller.state()
        assert state.current.title == "long"
        assert (state.settings.resolution, state.settings.fps) == ("360p", 15)
        assert state.settings.profile == "fast"
        assert [i.title for i in state.queue] == ["second"]
        before = state.position
        assert held - 4 <= before <= held + 1
        await asyncio.sleep(1.0)
        assert controller.state().position <= before + 0.3
        await http.post("/api/player/resume")
        await until(lambda: controller.state().position > before + 0.5, "to play on")


async def test_switching_channels_carries_the_playing_item_over(web, fake):
    http, controller = web
    await join(http, fake)
    update = fake.voice_state_updates[-1]
    assert update["guild_id"] == fake.guild_id, "a server channel names its guild"
    assert update["channel_id"] == fake.channel_id
    await http.post("/api/queue", json={"file": "long.mp4"})
    await http.post("/api/queue", json={"file": "shows/second.mp4"})
    await until(lambda: controller.state().position > 2.0, "to be a while in")
    reached = controller.state().position

    refused = await http.post("/api/voice/join", json={"channel_id": "no-such-channel"})
    assert refused.status_code == 404
    state = controller.state()
    assert state.current is not None and state.current.title == "long"
    assert state.channel is not None and state.channel.channel_id == fake.channel_id

    reply = await http.post("/api/voice/join", json={"channel_id": DM_CHANNEL})
    assert reply.status_code == 200, reply.text
    assert fake.voice_state_updates[-1]["channel_id"] == DM_CHANNEL

    await until(
        lambda: (
            controller.state().status == "playing"
            and controller.state().position > reached - 1
        ),
        "the same item to carry on in the new channel",
        timeout=40,
    )
    state = controller.state()
    assert state.current is not None and state.current.title == "long"
    assert [item.title for item in state.queue] == ["second"]
    assert state.channel is not None and state.channel.channel_id == DM_CHANNEL


async def test_switching_channels_while_paused_stays_paused(web, fake):
    http, controller = web
    await join(http, fake)
    await http.post("/api/queue", json={"file": "long.mp4"})
    await until(lambda: controller.state().position > 2.0, "to be a while in")
    await http.post("/api/player/pause")
    held = controller.state().position

    await http.post("/api/voice/join", json={"channel_id": DM_CHANNEL})
    await until(
        lambda: (
            controller.state().status == "paused"
            and controller.state().current is not None
        ),
        "the item to wait, paused, in the new channel",
        timeout=40,
    )
    assert abs(controller.state().position - held) < 1.5
    await asyncio.sleep(1.0)
    assert controller.state().status == "paused"


@pytest.mark.real_time
async def test_a_lost_discord_connection_does_not_lose_or_double_the_item(
    fake, library, tmp_path
):
    fake.voice_states = [{"channel_id": fake.channel_id, "user_id": "555"}]
    async with started(fake, library, Ledger(tmp_path / "ledger.sqlite3")) as (
        http,
        controller,
    ):
        await join(http, fake)
        await http.post("/api/queue", json={"file": "long.mp4"})
        await http.post("/api/queue", json={"file": "shows/second.mp4"})
        await until(lambda: controller.state().position > 2.0, "to be a while in")

        await fake.gateways[-1].drop(4004)

        await until(
            lambda: (
                controller.state().current is not None
                and controller.state().current.title == "long"
                and controller.state().status == "playing"
            ),
            "the item to be picked up again after reconnecting",
            timeout=60,
        )
        state = controller.state()
        assert [item.title for item in state.queue] == ["second"]


def _saved(n: int, kind: str = "file", detail: str | None = None) -> SavedItem:
    return SavedItem(
        item_id=f"q{n}",
        title=f"Song {n}",
        kind=kind,
        detail=detail or f"a/{n}.mp4",
        target=f"/m/{n}.mp4",
        resolve=False,
        titled=False,
    )


async def test_a_thing_can_be_forgotten_and_the_whole_history_cleared(
    fake, library, tmp_path
):
    ledger = Ledger(tmp_path / "ledger.sqlite3")
    for at, entry in enumerate(
        [_saved(1), _saved(1), _saved(2), _saved(3, "url", "https://x.test/v")], 1
    ):
        ledger.play_started(entry, None, now=float(at))
    async with started(fake, library, ledger) as (http, _):
        rows = (await http.get("/api/history")).json()
        assert len(rows) == 4
        gone = await http.post(
            "/api/history/forget", json={"kind": "file", "detail": "a/1.mp4"}
        )
        assert gone.json() == {"removed": 2}, "every play of it goes"
        left = (await http.get("/api/history")).json()
        assert [r["title"] for r in left] == ["Song 3", "Song 2"]
        url = await http.post(
            "/api/history/forget", json={"kind": "url", "detail": "a/2.mp4"}
        )
        assert url.json() == {"removed": 0}, "a link is not the file of the same name"
        cleared = await http.delete("/api/history")
        assert cleared.json() == {"removed": 2}
        assert (await http.get("/api/history")).json() == []
        again = await http.post(
            "/api/history/forget", json={"kind": "file", "detail": "a/1.mp4"}
        )
        assert again.json() == {"removed": 0}


async def test_incognito_leaves_no_plays_and_no_queue_in_the_ledger(
    fake, library, tmp_path
):
    ledger = Ledger(tmp_path / "ledger.sqlite3")
    async with started(fake, library, ledger) as (http, controller):
        await join(http, fake)
        await http.post("/api/settings", json={"incognito": True})
        assert controller.state().settings.incognito
        await http.post("/api/queue", json={"file": "long.mp4"})
        await http.post("/api/queue", json={"file": "first.mp4"})
        await until(lambda: controller.state().position > 1.0, "playing")
        controller._book.write_now()
        assert ledger.history() == [], "what was watched is not recorded"
        saved = ledger.resumable()
        assert saved is not None and saved.playing is None and len(saved.queue) == 0

        await http.post("/api/settings", json={"incognito": False})
        await http.post("/api/player/skip")
        await until(
            lambda: len(ledger.history()) >= 1, "a play to be recorded", timeout=30
        )
        assert controller.state().settings.incognito is False


async def test_incognito_keeps_what_is_watched_out_of_the_log(
    fake, library, tmp_path, capfd
):
    from strawberry_remote.common.logs import hidden

    async with started(fake, library, Ledger(tmp_path / "l.sqlite3")) as (http, _):
        assert hidden("A Title") == "A Title"
        await http.post("/api/settings", json={"incognito": True})
        assert is_private() and hidden("A Title") == "(private)"
        await http.post("/api/queue", json={"file": "first.mp4"})
        await http.post("/api/settings", json={"incognito": False})
    assert not is_private()


async def test_a_restored_session_never_turns_incognito_off(fake, library, tmp_path):
    """The bug this catches: picking the last session up restored its settings,
    incognito off included, over a configuration that asked for incognito."""
    path = tmp_path / "ledger.sqlite3"
    await _stopped_mid_song(fake, library, path)
    fake.voice_states = [{"channel_id": fake.channel_id, "user_id": "555"}]
    controller = Controller(
        lambda: Strawberry(fake.token),
        MediaFolder(library),
        settings=LIGHT.model_copy(update={"incognito": True}),
        ledger=Ledger(path),
    )
    await controller.start()
    try:
        await controller.wait_ready(10)
        await until(lambda: controller.state().current is not None, "picked up")
        assert controller.settings.incognito
        assert is_private()
    finally:
        await controller.close()
        set_private(False)
