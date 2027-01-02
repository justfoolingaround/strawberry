"""Subtitles through the whole player: tracks offered, English picked, switched from the remote."""

import shutil

import httpx
import pytest
from strawberry_cord_testing.media import make_clip

from strawberry_remote.core.facade import Strawberry
from strawberry_remote.core.media.subtitles import SubtitleBurner
from strawberry_remote.library.files import MediaFolder
from strawberry_remote.player.controller import Controller
from strawberry_remote.subtitles import CurrentSubtitles
from strawberry_remote.web.app import create_app
from strawberry_remote.web.auth import Authenticator

from .support.webui import LIGHT, PASSWORD, join, until

SRT = "1\n00:00:00,000 --> 00:00:30,000\n{}\n"


@pytest.fixture
def shelf(tmp_path, clip):
    root = tmp_path / "shelf"
    root.mkdir()
    make_clip(root / "film.mp4", seconds=8.0)
    shutil.copy(clip, root / "next.mp4")
    for name, text in (("en", "english"), ("ru", "russian"), ("fr", "french")):
        (root / f"film.{name}.srt").write_text(SRT.format(text))
    (root / "next.fr.srt").write_text(SRT.format("only french"))
    return root


@pytest.fixture
async def remote(fake, shelf):
    controller = Controller(lambda: Strawberry(fake.token), MediaFolder(shelf))
    controller.settings = LIGHT.model_copy()
    app = create_app(controller, Authenticator(PASSWORD), start_controller=False)
    await controller.start()
    await controller.wait_ready(10)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://t") as http:
        assert (
            await http.post("/api/login", json={"password": PASSWORD})
        ).status_code == 204
        yield http, controller, fake
    await controller.close()


async def play(http, controller, fake, name):
    await join(http, fake)
    await http.post("/api/queue", json={"file": name})
    await until(
        lambda: controller.state().status == "playing", f"{name} to start playing"
    )
    return controller.state().subtitles


async def test_the_english_track_is_chosen_and_the_others_are_on_offer(remote):
    http, controller, fake = remote
    offered = await play(http, controller, fake, "film.mp4")
    assert offered is not None
    assert [t.language for t in offered.tracks] == ["en", "fr", "ru"]
    chosen = next(t for t in offered.tracks if t.language == "en")
    assert (offered.selected, offered.mode) == (chosen.id, "auto")


async def test_the_remote_switches_tracks_while_the_item_plays(remote):
    http, controller, fake = remote
    offered = await play(http, controller, fake, "film.mp4")
    russian = next(t for t in offered.tracks if t.language == "ru")
    reply = await http.post("/api/subtitles", json={"track": russian.id})
    assert reply.status_code == 200, reply.text
    shown = reply.json()["subtitles"]
    assert shown["mode"] == russian.id
    await until(lambda: controller.state().subtitles.selected == russian.id, "russian")
    assert reply.json()["settings"]["subtitles"] == "auto"


async def test_off_is_kept_for_the_items_after_and_auto_brings_it_back(remote):
    http, controller, fake = remote
    await play(http, controller, fake, "film.mp4")
    reply = await http.post("/api/subtitles", json={"track": "off"})
    assert reply.json()["subtitles"]["selected"] is None
    assert reply.json()["settings"]["subtitles"] == "off"
    await http.post("/api/queue", json={"file": "next.mp4"})
    await http.post("/api/player/skip")
    await until(
        lambda: (
            controller.state().current is not None
            and controller.state().current.title.startswith("next")
        ),
        "the next item",
    )
    await until(lambda: controller.state().subtitles is not None, "its subtitles")
    assert controller.state().subtitles.selected is None
    back = await http.post("/api/subtitles", json={"track": "auto"})
    assert back.json()["settings"]["subtitles"] == "auto"


async def test_an_item_with_no_track_in_a_preferred_language_shows_none(remote):
    http, controller, fake = remote
    shown = await play(http, controller, fake, "next.mp4")
    assert [t.language for t in shown.tracks] == ["fr"]
    assert shown.selected is None
    reply = await http.post("/api/settings", json={"subtitle_languages": ["fr", "en"]})
    assert reply.status_code == 200
    await until(
        lambda: controller.state().subtitles.selected == shown.tracks[0].id,
        "the french track",
    )


async def test_a_track_the_item_does_not_have_is_refused(remote):
    http, controller, fake = remote
    await play(http, controller, fake, "film.mp4")
    reply = await http.post("/api/subtitles", json={"track": "sidecar-99"})
    assert reply.status_code == 409
    assert "no subtitle track" in reply.json()["detail"]


async def test_nothing_is_playing_so_nothing_can_be_switched(remote):
    http, _, _ = remote
    reply = await http.post("/api/subtitles", json={"track": "off"})
    assert reply.status_code == 409


async def test_the_chosen_cues_are_drawn_into_the_pictures_that_are_sent(
    remote, monkeypatch
):
    drawn = []
    original = SubtitleBurner.__call__

    def counting(self, frame, seconds):
        result = original(self, frame, seconds)
        drawn.append(result is not frame)
        return result

    monkeypatch.setattr(SubtitleBurner, "__call__", counting)
    http, controller, fake = remote
    await play(http, controller, fake, "film.mp4")
    await until(lambda: any(drawn), "a picture with subtitles drawn into it")
    await http.post("/api/subtitles", json={"track": "off"})
    seen = len(drawn)
    await until(lambda: len(drawn) > seen + 5, "more pictures")
    assert not any(drawn[seen + 2 :])


async def test_the_default_can_be_set_from_the_settings_too(remote):
    http, controller, fake = remote
    await play(http, controller, fake, "film.mp4")
    reply = await http.post("/api/settings", json={"subtitles": "off"})
    assert reply.json()["settings"]["subtitles"] == "off"
    assert reply.json()["subtitles"]["selected"] is None
    again = await http.post("/api/settings", json={"subtitles": "auto"})
    assert again.json()["settings"]["subtitles"] == "auto"
    await until(lambda: controller.state().subtitles.selected is not None, "english")


async def test_nothing_is_offered_once_the_item_is_over(remote):
    http, controller, fake = remote
    await play(http, controller, fake, "film.mp4")
    await http.post("/api/player/stop")
    await until(lambda: controller.state().current is None, "playback to stop")
    assert controller.state().subtitles is None


async def test_a_track_chosen_by_hand_survives_the_stream_being_reopened(
    remote, monkeypatch
):
    attached = []
    original = CurrentSubtitles.attach

    async def counting(self, entry, source, settings):
        attached.append(entry.item.id)
        await original(self, entry, source, settings)

    monkeypatch.setattr(CurrentSubtitles, "attach", counting)
    http, controller, fake = remote
    offered = await play(http, controller, fake, "film.mp4")
    russian = next(t for t in offered.tracks if t.language == "ru")
    await http.post("/api/subtitles", json={"track": russian.id})
    await http.post("/api/settings", json={"fps": 30})
    await until(lambda: len(attached) == 2, "the stream to be reopened")
    await until(
        lambda: (
            controller.state().subtitles is not None
            and controller.state().subtitles.selected == russian.id
        ),
        "russian again",
    )
