"""The command line's one-shot play: the link is looked up on the event loop,
so the source must be opened off it, and everything is closed however it ends."""

from __future__ import annotations

import asyncio
import time

import pytest

from strawberry_remote import sources
from strawberry_remote.core.media.source import ResolvedSource, Source
from strawberry_remote.ext.api import Streams
from strawberry_remote.headless import SourceRefused, StreamRequest, run


class FakeExtensions:
    """An extension registry whose lookup needs the loop to be running."""

    def __init__(self, video: str | None) -> None:
        self.video = video
        self.closed = 0

    async def streams(self, url: str, *, max_height: int) -> Streams | None:
        await asyncio.sleep(0.05)
        return Streams(video=self.video) if self.video else None

    async def close(self) -> None:
        self.closed += 1


class FakeVoice:
    region = "test"

    def __init__(self, fail: bool) -> None:
        self.fail = fail
        self.played: list[Source] = []

    async def go_live(self, source: Source, **options: object) -> None:
        self.played.append(source)
        if self.fail:
            raise ConnectionError("the voice server went away")


class FakeClient:
    def __init__(self, voice: FakeVoice) -> None:
        self.voice = voice

    async def __aenter__(self) -> FakeClient:
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None

    async def guild_of(self, channel_id: str) -> str:
        return "guild"

    async def join(self, channel_id: str, guild_id: str, **options: object):
        return self.voice


@pytest.fixture
def world(monkeypatch, clip):
    """Fake extensions and Discord; discards counted; a short lookup deadline,
    so a deadlocked loop fails quickly rather than after minutes."""
    extensions = FakeExtensions(str(clip))
    voice = FakeVoice(fail=False)
    discarded: list[Source] = []
    real_discard = Source.discard

    def discard(self: Source) -> None:
        discarded.append(self)
        real_discard(self)

    monkeypatch.setattr(run, "load_extensions", lambda: extensions)
    monkeypatch.setattr(run, "Strawberry", lambda token: FakeClient(voice))
    monkeypatch.setattr(Source, "discard", discard)
    monkeypatch.setattr(sources, "RESOLVE_TIMEOUT_SECONDS", 1)
    monkeypatch.setattr(ResolvedSource, "RETRY_SECONDS", 0.0)
    return extensions, voice, discarded


def _request(clip) -> StreamRequest:
    return StreamRequest(source="https://example.test/v", resolve=True, channel_id="1")


async def _watch_loop(gaps: list[float], stop: asyncio.Event) -> None:
    last = time.monotonic()
    while not stop.is_set():
        await asyncio.sleep(0.01)
        now = time.monotonic()
        gaps.append(now - last)
        last = now


async def test_a_looked_up_source_opens_without_blocking_the_loop(world, clip):
    extensions, voice, discarded = world
    gaps: list[float] = []
    stop = asyncio.Event()
    watcher = asyncio.create_task(_watch_loop(gaps, stop))
    await asyncio.wait_for(run.play_once("token", _request(clip)), 30)
    stop.set()
    await watcher
    assert len(voice.played) == 1 and voice.played[0].probe.video
    assert max(gaps) < 0.5, f"the loop stalled for {max(gaps):.1f}s"
    assert extensions.closed == 1
    assert discarded == voice.played


async def test_a_playback_that_fails_still_closes_everything(world, clip):
    extensions, voice, discarded = world
    voice.fail = True
    with pytest.raises(ConnectionError):
        await run.play_once("token", _request(clip))
    assert extensions.closed == 1
    assert discarded == voice.played


async def test_a_link_with_nothing_to_play_is_refused_and_closes_extensions(
    world, clip
):
    extensions, voice, discarded = world
    extensions.video = None
    with pytest.raises(SourceRefused):
        await asyncio.wait_for(run.play_once("token", _request(clip)), 30)
    assert extensions.closed == 1
    assert not voice.played and not discarded
