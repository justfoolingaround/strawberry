"""The web UI's pieces that need no Discord: files, auth, queue, config."""

from __future__ import annotations

import asyncio
import contextlib
from pathlib import Path

import pytest
from strawberry_cord import Cord, Discord, GatewayClosed

from strawberry_remote.errors import CommandError
from strawberry_remote.library.files import MediaFolder, OutsideMediaRoot
from strawberry_remote.models import Item, Settings
from strawberry_remote.player.controller import Controller
from strawberry_remote.quality.plan import grow_floor, stream_plan
from strawberry_remote.queue.playlist import Entry
from strawberry_remote.web.auth import Authenticator
from strawberry_remote.web.constants import MAX_FAILURES

NO_PLAYER = Cord(Path("/nowhere/straw-player"))
"""A player that does not start: logging in to Discord goes on without one."""


@pytest.fixture
def media(tmp_path):
    root = tmp_path / "media"
    (root / "shows").mkdir(parents=True)
    (root / "a.mp4").write_bytes(b"x" * 10)
    (root / "notes.txt").write_text("not media")
    (root / ".hidden.mp4").write_bytes(b"x")
    (root / "shows" / "b.mkv").write_bytes(b"y" * 20)
    secret = tmp_path / "secret.mp4"
    secret.write_bytes(b"secret")
    (root / "escape.mp4").symlink_to(secret)
    (root / "outside").symlink_to(tmp_path)
    return MediaFolder(root)


def test_listing_shows_media_and_folders_only_and_only_media_is_playable(media):
    listing = media.list("")
    assert [(e.name, e.kind) for e in listing.entries] == [
        ("shows", "dir"),
        ("a.mp4", "file"),
    ], "no notes, hidden files or symlinks out of the folder"
    assert listing.parent is None
    sub = media.list("shows")
    assert sub.path == "shows" and sub.parent == ""
    assert [e.name for e in sub.entries] == ["b.mkv"]
    with pytest.raises(FileNotFoundError):
        media.file("notes.txt")
    assert media.file("shows/b.mkv").name == "b.mkv"


@pytest.mark.parametrize(
    ("bad", "refusal"),
    [
        ("../secret.mp4", (OutsideMediaRoot, FileNotFoundError)),
        ("shows/../../secret.mp4", (OutsideMediaRoot, FileNotFoundError)),
        ("/etc/passwd", (OutsideMediaRoot, FileNotFoundError)),
        ("outside/secret.mp4", (OutsideMediaRoot, FileNotFoundError)),
        ("escape.mp4", OutsideMediaRoot),
    ],
    ids=["parent", "nested parent", "absolute", "directory symlink", "file symlink"],
)
def test_paths_cannot_leave_the_media_folder(media, bad, refusal):
    with pytest.raises(refusal):
        media.file(bad)


def test_auth_issues_a_session_for_the_right_password():
    auth = Authenticator("hunter2")
    assert auth.login("1.2.3.4", "wrong") is None
    token = auth.login("1.2.3.4", "hunter2")
    assert token and auth.valid(token)
    auth.logout(token)
    assert not auth.valid(token)
    assert not auth.valid(None) and not auth.valid("made-up")


@pytest.mark.parametrize(
    ("limits", "failures", "forgiven_after"),
    [({}, MAX_FAILURES, 61), ({"max_failures": 2, "lockout_seconds": 10}, 2, 11)],
    ids=["by default", "from the configuration"],
)
def test_auth_locks_out_a_guesser_then_forgives(limits, failures, forgiven_after):
    now = [0.0]
    auth = Authenticator("pw", clock=lambda: now[0], **limits)
    for _ in range(failures):
        assert auth.login("x", "no") is None
    assert auth.locked_out("x")
    assert auth.login("x", "pw") is None
    assert not auth.locked_out("someone else")
    now[0] += forgiven_after
    assert not auth.locked_out("x") and auth.login("x", "pw") is not None


def test_auth_sessions_expire():
    now = [0.0]
    auth = Authenticator("pw", clock=lambda: now[0])
    token = auth.login("x", "pw")
    assert auth.valid(token)
    now[0] += 31 * 24 * 3600
    assert not auth.valid(token)


def test_an_empty_password_is_refused():
    with pytest.raises(ValueError):
        Authenticator("")


def _item(n: int) -> Entry:
    return Entry(
        item=Item(id=f"q{n}", title=str(n), kind="url", detail=""),
        target="t",
        resolve=False,
    )


def test_auto_starts_at_1080p30_and_a_fixed_choice_is_exact():
    auto = stream_plan(Settings())
    assert (auto.width, auto.height, auto.fps) == (1920, 1080, 30)
    low = stream_plan(Settings(resolution="360p", fps=15))
    assert (low.width, low.height, low.fps) == (640, 360, 15)
    assert low.bitrate < auto.bitrate
    assert stream_plan(Settings(resolution="1080p", fps=60)).bitrate > auto.bitrate


@pytest.mark.parametrize(
    ("settings", "floor", "item", "grown"),
    [
        (Settings(), None, (1280, 720, 30.0), None),
        (Settings(), None, (1920, 1080, 60.0), (1920, 1080, 60)),
        (Settings(), (1920, 1080, 60), (640, 480, 24.0), None),
        (Settings(), None, (3840, 2160, 30.0), None),
        (Settings(resolution="480p", fps=30), None, (1920, 1080, 60.0), None),
        (
            Settings(resolution="480p", fps="auto"),
            None,
            (1920, 1080, 60.0),
            (1920, 1080, 60),
        ),
    ],
    ids=[
        "auto: a slower item",
        "auto: grows for a faster item",
        "auto: never shrinks",
        "auto: stops at 1080p",
        "fixed: never grows",
        "fixed resolution with auto fps: grows the rate",
    ],
)
def test_the_floor_grows_for_a_faster_item_in_auto_only(settings, floor, item, grown):
    assert grow_floor(settings, floor, item) == grown


async def test_a_login_discord_refuses_is_explained():
    @contextlib.asynccontextmanager
    async def refused():
        raise GatewayClosed(4004)
        yield

    controller = Controller(refused, NO_PLAYER)
    await controller.start()
    await asyncio.sleep(0.5)
    error = controller.state().error
    await controller.close()
    assert error is not None and "token" in error and "4004" in error


async def test_a_login_discord_refuses_is_not_tried_again(monkeypatch):
    """The bug this catches: a refused token was sent again every 30 s forever,
    which cannot help and is the kind of thing that gets an account noticed."""
    from strawberry_remote.player import controller as controller_module

    monkeypatch.setattr(controller_module, "RECONNECT_BACKOFF", (0.01,))
    attempts: list[int] = []

    @contextlib.asynccontextmanager
    async def refused():
        attempts.append(1)
        raise GatewayClosed(4004)
        yield

    controller = Controller(refused, NO_PLAYER)
    await controller.start()
    await asyncio.sleep(0.5)
    await controller.close()
    assert len(attempts) == 1


async def test_a_session_that_worked_is_tried_once_more_after_a_refusal(
    monkeypatch,
):
    """A refusal after a working session may be passing (it is what the fake
    sends on a drop): one more try, then no more if that is refused too."""
    from strawberry_remote.player import controller as controller_module

    monkeypatch.setattr(controller_module, "RECONNECT_BACKOFF", (0.01,))
    attempts: list[int] = []

    class _Client:
        async def wait(self) -> None:
            raise GatewayClosed(4004)

    @contextlib.asynccontextmanager
    async def once_then_refused():
        attempts.append(1)
        if len(attempts) > 1:
            raise GatewayClosed(4004)
        yield _Client()

    controller = Controller(once_then_refused, NO_PLAYER)
    monkeypatch.setattr(controller._channels, "load", _nothing)
    await controller.start()
    await asyncio.sleep(0.5)
    await controller.close()
    assert len(attempts) == 2


async def test_sessions_that_keep_being_refused_after_working_stop_at_last(
    monkeypatch,
):
    """The bug this catches: a session that logged in and was then refused made
    the next one count as a fresh start, so a revoked token reconnected forever."""
    from strawberry_remote.player import controller as controller_module
    from strawberry_remote.player.constants import FATAL_CLOSES_ALLOWED

    monkeypatch.setattr(controller_module, "RECONNECT_BACKOFF", (0.01,))
    attempts: list[int] = []

    class _Client:
        async def wait(self) -> None:
            raise GatewayClosed(4004)

    @contextlib.asynccontextmanager
    async def logs_in_then_refused():
        attempts.append(1)
        yield _Client()

    controller = Controller(logs_in_then_refused, NO_PLAYER)
    monkeypatch.setattr(controller._channels, "load", _nothing)
    await controller.start()
    await asyncio.sleep(0.5)
    await controller.close()
    assert len(attempts) == FATAL_CLOSES_ALLOWED


async def test_a_player_that_does_not_start_is_said_and_the_rest_goes_on(fake, library):
    controller = Controller(
        lambda: Discord(fake.token), NO_PLAYER, MediaFolder(library)
    )
    told = controller.subscribe()
    await controller.start()
    try:
        await controller.wait_ready(10)
        seen = [told.get_nowait() for _ in range(told.qsize())]
        assert any(
            m["type"] == "notice" and m["message"].startswith("Nothing can play")
            for m in seen
        )
        assert controller.directory().guilds, "channels are listed all the same"
        with pytest.raises(CommandError, match="could not join"):
            await controller.join(fake.channel_id, fake.guild_id)
    finally:
        await controller.close()


async def _nothing(*_args: object) -> None:
    return None
