"""What an extension keeps for a link lasts exactly as long as the item's source.

A torrent stayed held after its item stopped, was skipped, failed or was opened
ahead and then not wanted: holds followed the last two lookups, not playback.
"""

from __future__ import annotations

import asyncio

from strawberry.app.models import Item, Settings
from strawberry.app.player.prefetch import Prefetch
from strawberry.app.queue.playlist import Entry
from strawberry.core.media.accel import SOFTWARE_ONLY
from strawberry.ext.api import SourceExtension, Streams
from strawberry.ext.registry import Extensions

from .support.extensions import of
from .support.media import make_clip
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
