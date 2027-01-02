"""Subtitles through the whole player: tracks offered, picked, switched and refused."""

import asyncio
import shutil

import pytest
from av.stream import Disposition
from strawberry_cord import Playback, SubtitleFile, SubtitleStream
from strawberry_cord_testing.media import make_clip

from strawberry_remote.player import subtitles as current
from strawberry_remote.subtitles.reading import SubtitleUnavailable, read

from .support.subtitled import make_subtitled
from .support.webui import join, until

SRT = "1\n00:00:00,000 --> 00:00:30,000\n{}\n"


@pytest.fixture
def library(tmp_path, clip):
    root = tmp_path / "shelf"
    root.mkdir()
    make_clip(root / "film.mp4", seconds=8.0)
    shutil.copy(clip, root / "next.mp4")
    make_clip(root / "broken.mp4", seconds=8.0)
    for name, text in (("en", "english"), ("ru", "russian"), ("fr", "french")):
        (root / f"film.{name}.srt").write_text(SRT.format(text))
    (root / "next.fr.srt").write_text(SRT.format("only french"))
    (root / "broken.en.srt").write_text("these are no subtitles")
    return root


async def play(http, controller, fake, name):
    await join(http, fake)
    await http.post("/api/queue", json={"file": name})
    await until(lambda: controller.state().status == "playing", f"{name} to play")
    return controller.state().subtitles


def text_shown(controller) -> bytes | None:
    """The file the player was given to draw, if any."""
    shown = controller._playback.subtitles
    assert shown is None or isinstance(shown, SubtitleFile)
    return None if shown is None else shown.data


async def test_the_preferred_language_is_drawn_and_the_others_are_on_offer(web, fake):
    http, controller = web
    offered = await play(http, controller, fake, "film.mp4")
    assert [t.language for t in offered.tracks] == ["en", "fr", "ru"]
    assert (offered.selected, offered.mode) == (offered.tracks[0].id, "auto")
    assert not offered.loading
    assert b"english" in text_shown(controller)


async def test_the_remote_switches_tracks_while_the_item_plays(web, fake):
    http, controller = web
    offered = await play(http, controller, fake, "film.mp4")
    russian = next(t for t in offered.tracks if t.language == "ru")
    reply = await http.post("/api/subtitles", json={"track": russian.id})
    assert reply.status_code == 200, reply.text
    shown = reply.json()["subtitles"]
    assert (shown["mode"], shown["selected"]) == (russian.id, russian.id)
    assert reply.json()["settings"]["subtitles"] == "auto", "the default stays"
    await until(lambda: b"russian" in text_shown(controller), "russian")
    assert not controller.state().subtitles.loading


async def test_off_is_kept_for_the_items_after_and_auto_brings_it_back(web, fake):
    http, controller = web
    await play(http, controller, fake, "film.mp4")
    reply = await http.post("/api/subtitles", json={"track": "off"})
    assert reply.json()["subtitles"]["selected"] is None
    assert reply.json()["settings"]["subtitles"] == "off"
    assert text_shown(controller) is None
    await http.post("/api/queue", json={"file": "film.mp4"})
    first = controller.state().current.id
    await http.post("/api/player/skip")
    await until(
        lambda: (
            (now := controller.state()).status == "playing" and now.current.id != first
        ),
        "the next item",
    )
    assert controller.state().subtitles.selected is None
    await http.post("/api/subtitles", json={"track": "auto"})
    await until(lambda: b"english" in (text_shown(controller) or b""), "english")


async def test_an_item_without_a_preferred_language_shows_none_until_it_is_one(
    web, fake
):
    http, controller = web
    shown = await play(http, controller, fake, "next.mp4")
    assert [t.language for t in shown.tracks] == ["fr"]
    assert shown.selected is None and text_shown(controller) is None
    reply = await http.post("/api/settings", json={"subtitle_languages": ["fr", "en"]})
    assert reply.json()["subtitles"]["selected"] == shown.tracks[0].id


async def test_what_the_item_does_not_have_is_refused(web, fake):
    http, controller = web
    reply = await http.post("/api/subtitles", json={"track": "sidecar-1"})
    assert reply.status_code == 409, "nothing is playing"
    await play(http, controller, fake, "film.mp4")
    reply = await http.post("/api/subtitles", json={"track": "sidecar-99"})
    assert reply.status_code == 409
    assert "no such subtitle track" in reply.json()["detail"]
    assert controller.state().subtitles.mode == "auto"


async def test_nothing_is_offered_once_the_item_is_over(web, fake):
    http, controller = web
    await play(http, controller, fake, "film.mp4")
    await http.post("/api/player/stop")
    await until(lambda: controller.state().current is None, "playback to stop")
    assert controller.state().subtitles is None


async def test_a_track_chosen_by_hand_survives_the_stream_being_reopened(
    web, fake, monkeypatch
):
    http, controller = web
    offered = await play(http, controller, fake, "film.mp4")
    russian = next(t for t in offered.tracks if t.language == "ru")
    await http.post("/api/subtitles", json={"track": russian.id})
    await until(lambda: b"russian" in text_shown(controller), "russian")
    before = controller._playback
    await http.post("/api/settings", json={"codec": "VP8"})
    await until(
        lambda: controller._playback not in (None, before), "the stream reopened"
    )
    assert controller.state().subtitles.selected == russian.id
    assert b"russian" in text_shown(controller)


async def test_subtitles_the_player_cannot_read_leave_the_item_playing(web, fake):
    http, controller = web
    notices = controller.subscribe()
    await play(http, controller, fake, "broken.mp4")
    await until(lambda: controller.state().subtitles.tracks == [], "the track dropped")
    state = controller.state()
    assert (state.status, state.subtitles.selected) == ("playing", None)
    said = []
    while not notices.empty():
        message = notices.get_nowait()
        if message["type"] == "notice":
            said.append(message["message"])
    assert any("English subtitles cannot be shown" in text for text in said), said


async def test_a_slow_file_does_not_hold_the_item_up(web, fake, monkeypatch):
    """It starts without them, and they are drawn once they are there."""
    arrived = asyncio.Event()

    async def slowly(track):
        await arrived.wait()
        return await read(track)

    monkeypatch.setattr(current, "read", slowly)
    monkeypatch.setattr(current.CurrentSubtitles.ready, "__defaults__", (0.2,))
    http, controller = web
    offered = await play(http, controller, fake, "film.mp4")
    assert offered.loading and offered.selected == offered.tracks[0].id
    assert text_shown(controller) is None
    arrived.set()
    await until(lambda: b"english" in (text_shown(controller) or b""), "them drawn")
    assert not controller.state().subtitles.loading


async def test_a_track_that_cannot_be_fetched_is_no_longer_offered(
    web, fake, monkeypatch
):
    async def refuse(track):
        raise SubtitleUnavailable("the site answered 404")

    monkeypatch.setattr(current, "read", refuse)
    http, controller = web
    offered = await play(http, controller, fake, "film.mp4")
    assert [t.language for t in offered.tracks] == ["fr", "ru"]
    assert offered.selected is None and controller.state().status == "playing"


async def test_a_stream_inside_the_file_is_drawn_by_the_player(
    web, fake, library, monkeypatch
):
    refused = []
    watch = Playback.watch_subtitles

    def watching(self, callback):
        _ = watch(self, refused.append)
        return watch(self, callback)

    monkeypatch.setattr(Playback, "watch_subtitles", watching)
    make_subtitled(
        library / "inside.mkv",
        [("fre", "", Disposition(0)), ("eng", "", Disposition.default)],
    )
    http, controller = web
    offered = await play(http, controller, fake, "inside.mkv")
    assert [t.language for t in offered.tracks] == ["fr", "en"]
    assert controller._playback.subtitles == SubtitleStream(index=2)
    await until(lambda: controller._playback.started, "pictures")
    assert not refused
