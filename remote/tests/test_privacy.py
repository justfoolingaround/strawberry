"""Secrets planted in links never reach what others see, nor a log: the status
screen drawn into the stream, notices, errors, exceptions and log lines."""

from __future__ import annotations

import asyncio

import pytest

from strawberry_remote.common.privacy import loggable, shareable
from strawberry_remote.ext.yt_dlp.engine import ResolveFailed
from strawberry_remote.media import (
    Located,
    MediaReader,
    NoSuchStream,
    SourceUnavailable,
)

from .support.webui import join, until

PASSWORD = "hunter2canary"
SIGNATURE = "sigCANARY0123"
TRACKER = "tracker.canary.example"
SIGNED = f"https://viewer:{PASSWORD}@cdn.example.com:8443/v/abc?sig={SIGNATURE}#t"
MAGNET = (
    "magnet:?xt=urn:btih:0123456789abcdef0123456789abcdef01234567"
    + f"&dn=Show&tr=udp%3A%2F%2F{TRACKER}%3A80"
)
SECRETS = (PASSWORD, SIGNATURE, TRACKER, "udp%3A")


def clean(text: str) -> bool:
    """Whether `text` holds none of the planted secrets."""
    return not any(secret in text for secret in SECRETS)


def test_shared_text_keeps_only_hosts_and_a_short_hash():
    text = f"could not open {SIGNED} nor {MAGNET}"
    shared = shareable(text)
    assert shared == "could not open <cdn.example.com> nor magnet:01234567..."
    assert clean(shared)


def test_logged_text_keeps_the_path_but_no_credentials_query_or_trackers():
    logged = loggable(f"opening {SIGNED} and {MAGNET}")
    assert "https://cdn.example.com:8443/v/abc" in logged
    assert "magnet:01234567..." in logged
    assert clean(logged)


def test_a_malformed_link_is_made_safe_without_raising():
    assert shareable("http://h:notaport/x?sig=1") == "<h>"
    assert loggable("http://u:p@h:notaport/x?sig=1") == "http://h:notaport/x"


async def test_a_source_that_cannot_be_found_or_opened_names_no_secret(
    cord, monkeypatch
):
    async def nothing() -> None:
        return None

    reader = MediaReader(cord)
    with pytest.raises(NoSuchStream) as missing:
        await reader.open(SIGNED, nothing)
    assert clean(str(missing.value)) and "cdn.example.com" in str(missing.value)

    # Nothing listens there: the player's error names the link it could not open.
    broken = f"http://viewer:{PASSWORD}@127.0.0.1:9/v.mp4?sig={SIGNATURE}"

    async def gone() -> Located:
        return Located(video=broken)

    monkeypatch.setattr(MediaReader, "RETRY_SECONDS", 0.0)
    with pytest.raises(SourceUnavailable) as failed:
        await reader.open(MAGNET, gone)
    assert clean(str(failed.value)), str(failed.value)
    assert "magnet:01234567..." in str(failed.value), "what was asked for, to act on"


async def test_a_failing_item_shows_no_secret_on_the_stream_or_the_remote(
    web, fake, monkeypatch
):
    """The status screen is drawn into the stream: everyone in the call sees it.
    The title here is the client's own, a link pasted as the name."""
    http, controller = web
    opened = MediaReader.open

    async def refuse(self, target, *args, **kwargs):
        if "cdn.example.com" not in str(target):
            return await opened(self, target, *args, **kwargs)
        raise ResolveFailed(f"gave up on {SIGNED} after {MAGNET}")

    monkeypatch.setattr(MediaReader, "open", refuse)
    drawn: list[str] = []
    show = controller._show_slate

    def recorded(kind, detail=""):
        show(kind, detail)
        drawn.append(controller._slate_detail)

    monkeypatch.setattr(controller, "_show_slate", recorded)
    await join(http, fake)
    await http.post("/api/queue", json={"file": "first.mp4"})  # a stream to draw on
    await until(lambda: controller.state().status == "playing", "the first item")
    queue = controller.subscribe()
    await http.post("/api/queue", json={"url": SIGNED, "title": f"see {SIGNED}"})
    await http.post("/api/player/skip")
    notices: list[dict[str, str]] = []
    deadline = asyncio.get_running_loop().time() + 10
    while asyncio.get_running_loop().time() < deadline:
        message = await asyncio.wait_for(queue.get(), 5)
        if message["type"] == "notice":
            notices.append(message)
            if message["level"] == "error":
                break
    assert notices and notices[-1]["level"] == "error"
    assert "cdn.example.com" in notices[-1]["message"]
    for notice in notices:
        assert clean(notice["message"]), notice
    assert any("cdn.example.com" in detail for detail in drawn), drawn
    for detail in drawn:
        assert clean(detail), detail
    assert clean(controller.state().error or "")


async def test_a_link_queued_with_no_name_is_not_named_by_its_password(web):
    """With nothing after the last slash, the title was the link's
    user:password@host, shown on the remote, the stream and in logs."""
    http, controller = web
    bare = f"https://viewer:{PASSWORD}@cdn.example.com:8443/?sig={SIGNATURE}"
    reply = await http.post("/api/queue", json={"url": bare})
    assert reply.status_code < 300, reply.text
    titles = [item.title for item in controller.state().queue]
    assert titles == ["cdn.example.com"]


def test_incognito_set_from_the_start_hides_what_is_watched(fake, library):
    """The bug this catches: incognito in the configuration was applied only once
    switched on later, so the log named what played and the history kept it."""
    from strawberry_cord import Cord, Discord
    from strawberry_cord_testing.binary import BINARY

    from strawberry_remote.common.logs import is_private, set_private
    from strawberry_remote.library.files import MediaFolder
    from strawberry_remote.models import Settings
    from strawberry_remote.player.controller import Controller

    try:
        controller = Controller(
            lambda: Discord(fake.token),
            Cord(BINARY),
            MediaFolder(library),
            settings=Settings(incognito=True),
        )
        assert is_private() and controller._book.incognito
    finally:
        set_private(False)


@pytest.mark.parametrize(
    ("clean_up", "shown"), [(shareable, "<<link>>"), (loggable, "<link>")]
)
def test_a_malformed_link_is_hidden_not_a_crash(clean_up, shown):
    """The bug this catches: a title holding `https://[broken` made the cleaning
    itself raise, taking the log line or the error with it."""
    assert clean_up(f"see https://[broken{SIGNATURE} now") == f"see {shown} now"


def test_a_magnet_in_capitals_is_cut_like_any_other():
    shouting = MAGNET.replace("magnet:", "MAGNET:")
    assert clean(loggable(shouting)) and clean(shareable(shouting))


def test_the_status_screen_shows_no_link_from_a_title():
    """The bug this catches: titles went onto the screen everyone watching sees
    as they were, a signed link in one included."""
    from strawberry_remote.models import Item
    from strawberry_remote.quality.buffering import Buffering
    from strawberry_remote.screens.status import buffering_message, status_message

    titled = Item(id="q1", title=f"watch {SIGNED}", kind="url", detail="-")
    up_next = status_message("idle", f"from {SIGNED}", [titled], None)
    buffering = buffering_message(
        title=titled.title,
        stream="720p30",
        position=1.0,
        duration=None,
        reading=Buffering(have=1, need=2, eta=None),
        channel=None,
    )
    for shown in (up_next.detail, *up_next.upcoming, *buffering.facts):
        assert clean(shown), shown
    assert up_next.upcoming == ("watch <cdn.example.com>",)
