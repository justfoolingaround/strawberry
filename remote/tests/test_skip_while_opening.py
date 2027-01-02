"""Skipping an item while it opens or gets ready: it must leave no trace.

An item skipped while it opened could fail later and put its error on the item
playing by then; and one whose opening and skip both landed before the runner looked
was played anyway.
"""

from __future__ import annotations

import asyncio

from strawberry_remote.media import Source, SourceUnavailable
from strawberry_remote.player.controller import Controller
from strawberry_remote.queue.playlist import Entry

from .support.webui import join, until


def _title(entry: Entry) -> str:
    return entry.item.title


async def _queue(http, *files: str) -> None:
    for name in files:
        reply = await http.post("/api/queue", json={"file": name})
        assert reply.status_code in (200, 201, 204), reply.text


def _playing(controller: Controller, title: str) -> bool:
    state = controller.state()
    return (
        state.current is not None
        and state.current.title == title
        and state.status == "playing"
    )


async def test_an_item_skipped_while_opening_that_then_fails_leaves_no_trace(
    web, fake, monkeypatch, logs
):
    http, controller = web
    original = controller._take_source
    opening = asyncio.Event()
    fail_now = asyncio.Event()

    async def take(entry: Entry) -> Source:
        if _title(entry) == "first":
            opening.set()
            await fail_now.wait()
            raise SourceUnavailable("the first item could not be had")
        return await original(entry)

    monkeypatch.setattr(controller, "_take_source", take)
    await join(http, fake)
    await _queue(http, "first.mp4", "long.mp4")
    await until(opening.is_set, "the first item opening")
    _ = await http.post("/api/player/skip")
    await until(lambda: _playing(controller, "long"), "the next item playing")
    fail_now.set()
    await asyncio.sleep(0.5)
    assert controller.state().error is None
    assert not any(
        "could not be had" in e.message
        for e in logs.records
        if "shown to the user" in e.message
    )
    assert _playing(controller, "long")


async def test_an_item_skipped_as_it_opened_is_not_played(web, fake, monkeypatch):
    """Opened and skipped before the runner looked: the skip wins."""
    http, controller = web
    original = controller._take_source
    opened: list[Source] = []
    discarded: list[Source] = []

    async def take(entry: Entry) -> Source:
        source = await original(entry)
        if _title(entry) == "first":
            opened.append(source)
            real = source.discard

            def discard() -> None:
                discarded.append(source)
                real()

            monkeypatch.setattr(source, "discard", discard)
            controller._interrupt_current("skip")
        return source

    started: list[str] = []
    real_started = controller._play_started

    def play_started(entry: Entry) -> int | None:
        started.append(_title(entry))
        return real_started(entry)

    monkeypatch.setattr(controller, "_take_source", take)
    monkeypatch.setattr(controller, "_play_started", play_started)
    await join(http, fake)
    await _queue(http, "first.mp4", "long.mp4")
    await until(lambda: _playing(controller, "long"), "the next item playing")
    await until(lambda: bool(discarded), "what the skipped item opened closed")
    assert opened and discarded == opened
    assert started == ["long"], "the skipped item was played"
