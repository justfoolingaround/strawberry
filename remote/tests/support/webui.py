"""Helpers for driving the web UI in tests."""

import asyncio

from strawberry_remote.models import Settings

PASSWORD = "correct horse"

LIGHT = Settings(resolution="240p", fps=15, profile="fast")


async def until(predicate, what, timeout=20.0):
    deadline = asyncio.get_running_loop().time() + timeout
    while not predicate():
        if asyncio.get_running_loop().time() > deadline:
            raise AssertionError(f"timed out waiting for {what}")
        await asyncio.sleep(0.05)


async def join(http, fake):
    reply = await http.post(
        "/api/voice/join",
        json={"channel_id": fake.channel_id, "guild_id": fake.guild_id},
    )
    assert reply.status_code == 200, reply.text
    return reply.json()
