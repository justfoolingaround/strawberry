"""What an extension keeps for a link lasts exactly as long as the item's source.

A torrent stayed held after its item stopped, was skipped, failed or was opened
ahead and then not wanted: holds followed the last two lookups, not playback.
"""

from __future__ import annotations

import asyncio

import pytest
from strawberry_cord_testing.media import make_clip

from strawberry_remote.core.media.accel import SOFTWARE_ONLY
from strawberry_remote.core.media.source import SourceUnavailable
from strawberry_remote.core.media.source.resolved import ResolvedSource
from strawberry_remote.ext.api import SourceExtension, Streams
from strawberry_remote.ext.registry import Extensions
from strawberry_remote.models import Item, Settings
from strawberry_remote.player.prefetch import Prefetch
from strawberry_remote.queue.playlist import Entry

from .support.extensions import of
from .support.webui import until

URL = "https://served.test/watch/1"


class Served(SourceExtension):
    def __init__(self, clip: str) -> None:
        self.clip = clip
        self.released: list[str] = []

    async def streams(self, url: str, *, max_height: int) -> Streams | None:
        return Streams(video=self.clip, title="served")

    async def release(self, url: str) -> None:
        self.released.append(url)


def _setup(tmp_path) -> tuple[Served, Prefetch, Entry]:
    served = Served(str(make_clip(tmp_path / "c.mp4", seconds=1.0)))
    extensions = Extensions([of(served, "served", hosts=("served.test",))])
    ahead = Prefetch(lambda: 720, extensions, lambda: SOFTWARE_ONLY)
    item = Item(id="q1", title="one", kind="url", detail=URL)
    return served, ahead, Entry(item=item, target=URL, resolve=True)


async def test_a_link_is_let_go_once_when_its_source_is_done_with(tmp_path):
    served, ahead, entry = _setup(tmp_path)
    source = await ahead.take(entry)
    await asyncio.sleep(0.05)
    assert served.released == [], "still playing"
    source.discard()
    await until(lambda: served.released == [URL], "the link let go")
    source.discard()
    await asyncio.sleep(0.05)
    assert served.released == [URL], "let go once"


async def test_a_link_opened_ahead_and_not_wanted_is_let_go(tmp_path):
    served, ahead, entry = _setup(tmp_path)
    ahead.start(entry, None, Settings())
    await until(lambda: ahead.ready(entry.item.id), "the item opened ahead")
    ahead.drop()
    await until(lambda: served.released == [URL], "the link let go")


async def test_a_link_that_will_not_open_is_let_go(tmp_path, monkeypatch):
    """The bug this catches: the extension held the torrent as soon as it gave
    the address; when the file there would not open no source ever existed to
    let it go."""
    monkeypatch.setattr(ResolvedSource, "RETRY_SECONDS", 0.01)
    served, ahead, entry = _setup(tmp_path)
    broken = tmp_path / "not-media.mp4"
    broken.write_text("this is no video")
    served.clip = str(broken)
    with pytest.raises(SourceUnavailable):
        _ = await ahead.take(entry)
    await until(lambda: served.released == [URL], "the link let go")


async def test_the_same_link_queued_twice_is_let_go_when_both_are_done(tmp_path):
    """The bug this catches: the item playing and the same link opened ahead
    shared one hold, so the first to finish let go of the other's."""
    served, ahead, entry = _setup(tmp_path)
    again = entry.model_copy(
        update={"item": entry.item.model_copy(update={"id": "q2"})}
    )
    first = await ahead.take(entry)
    second = await ahead.take(again)
    first.discard()
    await asyncio.sleep(0.1)
    assert served.released == [], "the second still plays it"
    second.discard()
    await until(lambda: served.released == [URL], "let go once both are done")


async def test_a_link_opened_ahead_that_will_not_open_is_let_go(tmp_path, monkeypatch):
    monkeypatch.setattr(ResolvedSource, "RETRY_SECONDS", 0.01)
    served, ahead, entry = _setup(tmp_path)
    broken = tmp_path / "not-media.mp4"
    broken.write_text("this is no video")
    served.clip = str(broken)
    ahead.start(entry, None, Settings())
    await until(lambda: served.released == [URL], "the link let go")
