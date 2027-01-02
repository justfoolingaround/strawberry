"""A picture of what is playing, for the remote's big artwork tile.

Not live: a client asks again every few seconds. While the stream carries
the picture it is taken from the stream; with none sent (audio-only) it is the
source's own cover art or a frame of it.
"""

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from typing import Annotated, final

from strawberry_cord import Preview

from strawberry_remote.library.constants import WIDTH
from strawberry_remote.media import MediaReader
from strawberry_remote.queue.playlist import Entry
from strawberry_remote.screens.constants import (
    KEEP_DECODING_SECONDS,
    PICTURE_REUSE_SECONDS,
    RELEASE_GRACE_SECONDS,
)


@dataclass(frozen=True, slots=True)
class NowPlaying:
    item_id: str
    position: float
    entry: Entry | None
    preview: Annotated[Preview | None, "the open stream's preview, when there is one"]
    picture_on_wire: Annotated[
        bool, "whether the stream is carrying the item's picture, not a status screen"
    ]


@final
class Artwork:
    def __init__(self, reader: MediaReader) -> None:
        self._reader = reader
        self._taken_for: tuple[str, int] | None = None
        self._picture: bytes | None = None
        self._stop_listening: Callable[[], None] | None = None
        self._keep_until = 0.0

    async def of(self, playing: NowPlaying) -> bytes | None:
        preview = playing.preview
        if preview is not None and preview.supported:
            if not playing.picture_on_wire:
                return None
            self._keep_decoding(preview)
            return preview.latest
        if playing.entry is None:
            return None
        moment = (playing.item_id, int(playing.position // PICTURE_REUSE_SECONDS))
        if self._taken_for != moment:
            source = file_to_take_it_from(playing.entry)
            if source is None:
                return None
            picture = await self._reader.still(source, playing.position, width=WIDTH)
            self._taken_for, self._picture = moment, picture
        return self._picture

    def _keep_decoding(self, preview: Preview) -> None:
        """The preview decodes only while someone listens; asking for artwork
        is a reason to, for a little while."""
        loop = asyncio.get_running_loop()
        self._keep_until = loop.time() + KEEP_DECODING_SECONDS
        if self._stop_listening is None:
            self._stop_listening = preview.listen(lambda _jpeg: None)
            _ = loop.call_later(
                KEEP_DECODING_SECONDS + RELEASE_GRACE_SECONDS, self._release
            )

    def _release(self) -> None:
        loop = asyncio.get_running_loop()
        if self._stop_listening is None:
            return
        if loop.time() < self._keep_until:
            _ = loop.call_later(
                self._keep_until - loop.time() + RELEASE_GRACE_SECONDS, self._release
            )
            return
        stop, self._stop_listening = self._stop_listening, None
        stop()


def file_to_take_it_from(entry: Entry) -> str | None:
    """A file's path. A resolved link's address is not kept once it is
    playing, so those have none."""
    return None if entry.resolve else entry.target
