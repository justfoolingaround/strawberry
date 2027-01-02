"""Autoplay: when the queue runs out, the source says what follows."""

import asyncio

import httpx
import pytest
from strawberry_cord import Cord, Discord
from strawberry_cord_testing.binary import BINARY

from strawberry_remote.ext.api import (
    Capability,
    ExtensionError,
    ListedVideo,
    SourceExtension,
)
from strawberry_remote.ext.registry import Extensions
from strawberry_remote.library.files import MediaFolder
from strawberry_remote.media import MediaReader
from strawberry_remote.models import Item
from strawberry_remote.player.controller import Controller
from strawberry_remote.queue import autoplay as autoplay_module
from strawberry_remote.queue.autoplay import Autoplay
from strawberry_remote.queue.intake import Intake
from strawberry_remote.queue.playlist import Entry, Playlist
from strawberry_remote.web.app import create_app
from strawberry_remote.web.auth import Authenticator

from .support.extensions import of
from .support.webui import LIGHT, PASSWORD


class Series(SourceExtension):
    """Episodes `series://show/1` .. `series://show/3`; each offers the next."""

    def __init__(self):
        self.asked: list[str] = []
        self.fail: str | None = None
        self.hang = False
        self.started = asyncio.Event()
        self.gate: asyncio.Event | None = None

    async def following(self, url):
        self.asked.append(url)
        self.started.set()
        if self.gate is not None:
            _ = await self.gate.wait()
        if self.hang:
            await asyncio.Event().wait()
        if self.fail:
            raise ExtensionError(self.fail)
        stem, _, number = url.rpartition("/")
        if not number.isdigit() or int(number) >= 3:
            return None
        return ListedVideo(
            url=f"{stem}/{int(number) + 1}",
            title=f"Episode {int(number) + 1}",
            duration=42.0,
        )


def extensions_of(series):
    return Extensions(
        [
            of(
                series,
                "series",
                hosts=(),
                schemes=("series",),
                capabilities=Capability.NEXT,
            )
        ]
    )


def entry(playlist, url="series://show/1", title="Episode 1", auto=False):
    return Entry(
        item=Item(id=playlist.new_id(), title=title, kind="url", detail=url, auto=auto),
        target=url,
        resolve=True,
        titled=True,
    )


@pytest.fixture
def series():
    return Series()


@pytest.fixture
def parts(series):
    playlist = Playlist()
    extensions = extensions_of(series)
    intake = Intake(playlist, None, extensions, MediaReader(Cord(BINARY)))
    return playlist, Autoplay(extensions, intake), series


async def test_what_the_source_says_follows_is_offered_as_an_entry_marked_auto(parts):
    playlist, autoplay, series = parts
    found = await autoplay.after(entry(playlist))
    assert found is not None and found.auto
    assert (found.target, found.item.title, found.item.duration) == (
        "series://show/2",
        "Episode 2",
        42.0,
    )
    assert found.resolve and found.titled
    assert series.asked == ["series://show/1"]


async def test_nothing_follows_the_last_one(parts):
    playlist, autoplay, _ = parts
    assert await autoplay.after(entry(playlist, "series://show/3")) is None


async def test_a_file_from_the_media_folder_has_no_follow_up_to_ask_for(parts):
    playlist, autoplay, series = parts
    local = entry(playlist).model_copy(
        update={"item": Item(id="q9", title="a", kind="file", detail="a.mp4")}
    )
    assert await autoplay.after(local) is None
    assert series.asked == []


async def test_a_follow_up_that_already_played_ends_the_chain(parts):
    """Two videos that each offer the other must not play for ever."""
    playlist, autoplay, series = parts
    first = await autoplay.after(entry(playlist, "series://show/1"))
    assert first is not None
    again = await autoplay.after(entry(playlist, "series://show/1"))
    assert again is None, "episode 2 was already offered after episode 1"


async def test_a_source_that_fails_or_hangs_costs_only_the_autoplay(parts, monkeypatch):
    playlist, autoplay, series = parts
    series.fail = "the source is down"
    assert await autoplay.after(entry(playlist)) is None
    series.fail = None
    series.hang = True
    monkeypatch.setattr(autoplay_module, "AUTOPLAY_LOOKUP_SECONDS", 0.05)
    assert await autoplay.after(entry(playlist)) is None


def test_what_a_person_adds_replaces_a_guess_and_a_guess_never_replaces_a_person():
    playlist = Playlist()
    guess = entry(playlist, "series://show/2", auto=True)
    playlist.add(guess)
    assert len(playlist) == 1
    chosen = entry(playlist, "series://other/1", "Chosen")
    playlist.add(chosen)
    assert [e.item.title for e in playlist.entries()] == ["Chosen"]
    playlist.add(guess)
    assert [e.item.title for e in playlist.entries()] == ["Chosen", "Episode 1"]


def test_a_newer_guess_replaces_an_older_one():
    playlist = Playlist()
    playlist.add(entry(playlist, "series://a/1", "Old", auto=True))
    playlist.add(entry(playlist, "series://b/1", "New", auto=True))
    assert [e.item.title for e in playlist.entries()] == ["New"]


def test_many_added_at_once_replace_the_guess_too_even_at_the_front():
    playlist = Playlist()
    playlist.add(entry(playlist, "series://show/2", auto=True))
    playlist.add_many(
        [entry(playlist, "series://a/1", "A"), entry(playlist, "series://a/2", "B")],
        front=True,
    )
    assert [e.item.title for e in playlist.entries()] == ["A", "B"]


@pytest.fixture
async def player(fake, library, series):
    controller = Controller(
        lambda: Discord(fake.token),
        Cord(BINARY),
        MediaFolder(library),
        extensions=extensions_of(series),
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


async def settled(controller):
    while controller._tasks:
        await asyncio.gather(*controller._tasks)


async def test_autoplay_is_off_until_it_is_asked_for(player, series):
    http, controller = player
    assert (await http.get("/api/state")).json()["settings"]["autoplay"] is False
    controller._line_up_next(entry(controller.playlist))
    await settled(controller)
    assert series.asked == [] and len(controller.playlist) == 0


async def test_with_autoplay_on_the_queue_gets_what_follows_when_it_would_run_dry(
    player,
):
    http, controller = player
    reply = await http.post("/api/settings", json={"autoplay": True})
    assert reply.status_code == 200 and reply.json()["settings"]["autoplay"] is True
    controller._line_up_next(entry(controller.playlist))
    await settled(controller)
    queued = (await http.get("/api/state")).json()["queue"]
    assert [(i["title"], i["auto"]) for i in queued] == [("Episode 2", True)]
    assert controller.playlist.entries()[0].auto


async def test_nothing_is_asked_when_something_is_already_queued(player, series):
    http, controller = player
    _ = await http.post("/api/settings", json={"autoplay": True})
    _ = await http.post("/api/queue", json={"url": "series://other/1", "title": "Mine"})
    controller._line_up_next(entry(controller.playlist))
    await settled(controller)
    assert series.asked == []


async def test_what_the_person_does_while_the_source_is_asked_wins(player, series):
    http, controller = player
    _ = await http.post("/api/settings", json={"autoplay": True})
    series.started.clear()
    series.gate = asyncio.Event()
    controller._line_up_next(entry(controller.playlist))
    await series.started.wait()
    _ = await http.post("/api/queue", json={"url": "series://other/1", "title": "Mine"})
    series.gate.set()
    await settled(controller)
    assert [e.item.title for e in controller.playlist.entries()] == ["Mine"]

    _ = await http.post("/api/queue/clear")
    series.started.clear()
    series.gate = asyncio.Event()
    controller._line_up_next(entry(controller.playlist))
    await series.started.wait()
    _ = await http.post("/api/settings", json={"autoplay": False})
    series.gate.set()
    await settled(controller)
    assert len(controller.playlist) == 0, (
        "turned off while asking: the answer is dropped"
    )


async def _asked_while(controller, series, show, during):
    """Ask what follows a show's first episode; `during` runs meanwhile."""
    series.started.clear()
    series.gate = asyncio.Event()
    asked = entry(controller.playlist, f"series://{show}/1")
    controller._entry = asked
    controller._line_up_next(asked)
    await series.started.wait()
    await during(asked)
    series.gate.set()
    await settled(controller)


async def test_an_answer_belongs_to_the_item_it_was_asked_for(
    player, series, monkeypatch
):
    """The bug this catches: what follows A was queued after a stop, or behind
    another item that had started meanwhile, and once A had ended nothing
    started it."""
    http, controller = player
    _ = await http.post("/api/settings", json={"autoplay": True})
    kicked: list[int] = []
    monkeypatch.setattr(controller, "_kick", lambda: kicked.append(1))

    async def stopped(_asked):
        _ = await http.post("/api/player/stop")

    await _asked_while(controller, series, "a", stopped)
    assert len(controller.playlist) == 0, "stopped while asking: dropped"

    async def another(_asked):
        controller._entry = entry(controller.playlist, "series://film/9", "Film")

    await _asked_while(controller, series, "b", another)
    assert len(controller.playlist) == 0, "another item plays now: dropped"

    async def ended(_asked):
        controller._entry = None

    await _asked_while(controller, series, "c", ended)
    assert [e.item.title for e in controller.playlist.entries()] == ["Episode 2"]
    assert kicked, "it ended while asking: what follows starts"


async def test_turning_autoplay_off_stops_asking_and_on_asks_for_what_is_playing(
    player, series
):
    http, controller = player
    playing = entry(controller.playlist)
    controller._entry = playing
    _ = await http.post("/api/settings", json={"autoplay": True})
    await settled(controller)
    assert series.asked == [playing.target], "switched on mid-episode: line up the next"
    _ = await http.post("/api/queue/clear")
    _ = await http.post("/api/settings", json={"autoplay": False})
    series.asked.clear()
    controller._line_up_next(playing)
    await settled(controller)
    assert series.asked == []


@pytest.mark.parametrize("url", ["series://show/1", "not a link", "https://["])
async def test_repeat_or_invalid_offer_is_discarded(parts, monkeypatch, url):
    playlist, autoplay, series = parts

    async def repeat(_):
        return ListedVideo(url=url)

    monkeypatch.setattr(series, "following", repeat)
    assert await autoplay.after(entry(playlist)) is None


async def test_slow_answer_cannot_replace_a_newer_lookup(parts):
    playlist, autoplay, series = parts
    gate = series.gate = asyncio.Event()
    old = asyncio.create_task(autoplay.after(entry(playlist)))
    await series.started.wait()
    series.gate = None
    assert await autoplay.after(entry(playlist, "series://other/3")) is None
    gate.set()
    assert await old is None
    assert await autoplay.after(entry(playlist)) is not None


async def test_open_failure_does_not_request_autoplay(player, series, monkeypatch):
    http, controller = player
    await http.post("/api/settings", json={"autoplay": True})

    async def fail(entry):
        raise OSError("unavailable")

    monkeypatch.setattr(controller, "_take_source", fail)
    assert await controller._play_entry(None, entry(controller.playlist)) is None
    await settled(controller)
    assert not series.asked and not controller.playlist.entries()
