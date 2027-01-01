"""Watching the gateway for each item leaves nothing behind when the item ends."""

from __future__ import annotations

import asyncio

import pytest

from .support.webui import join, until

pytestmark = pytest.mark.usefixtures("fast_time")


def _gateway_waits() -> int:
    return sum(
        1
        for task in asyncio.all_tasks()
        if getattr(task.get_coro(), "__qualname__", "").endswith("Gateway.wait")
    )


async def test_items_played_leave_no_gateway_watcher_behind(web, fake):
    """The bug this catches: each item shielded a fresh wait on the gateway; the
    wait outlived the item, so a server up for weeks gathered one per item."""
    http, controller = web
    await join(http, fake)
    for _ in range(3):
        await http.post("/api/queue", json={"file": "first.mp4"})
    await until(lambda: controller.state().status == "playing", "playing")
    await until(
        lambda: controller.state().status == "idle" and not controller.state().queue,
        "all three played",
        timeout=40,
    )
    assert _gateway_waits() == 0
