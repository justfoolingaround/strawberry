"""One source that can be replaced while the tracks keep running.

A stream that stays open between items needs its tracks to outlive the source
they were started on. The tracks talk to this instead of to a source: it
forwards to whichever source is current, and `switch` points it at another (the
playback then restarts the tracks, which reopen through it).
"""

import threading
import weakref
from collections.abc import Callable, Iterator
from typing import Annotated, Protocol, final

from strawberry_remote.core.media.frames import Timed, VideoPayload
from strawberry_remote.core.media.source.types import MediaSource, PacketReader
from strawberry_remote.core.playback.constants import OPUS_SILENCE, SILENT


class _Reader(Protocol):
    def iter_timed(self) -> Iterator[Timed[object]]: ...


@final
class _Silence:
    """Silent Opus packets, for a source that has no audio of its own."""

    def __init__(self, alone: Callable[[], bool]) -> None:
        self._alone = alone
        self._closed = False

    def iter_timed(self) -> Iterator[Timed[bytes]]:
        # No timestamps: the run starts where the picture does (a seek 10 minutes
        # in included), and the sender paces these by count.
        while not self._closed and not self._alone():
            yield Timed(None, OPUS_SILENCE)

    def close(self) -> None:
        self._closed = True


@final
class SourceSwitch:
    def __init__(
        self, initial: MediaSource, alone: Callable[[], bool] = lambda: False
    ) -> None:
        self._alone = alone
        self.tap: Annotated[
            Callable[[Timed[VideoPayload]], None] | None,
            "shown each video payload on its way to the sender",
        ] = None
        self._lock = threading.Lock()
        self._current: MediaSource = initial
        self._owners: Annotated[
            weakref.WeakKeyDictionary[object, MediaSource],
            "which source handed out which reader, so `release` finds its way back",
        ] = weakref.WeakKeyDictionary()

    @property
    def current(self) -> MediaSource:
        return self._current

    def switch(self, source: MediaSource) -> MediaSource:
        """Make `source` the one the next `reader` calls open; returns the old."""
        with self._lock:
            old, self._current = self._current, source
        return old

    @property
    def seekable(self) -> bool:
        return self._current.seekable

    @property
    def has_audio(self) -> bool:
        return True

    def reader(self, media: str) -> tuple[object, _Reader]:
        with self._lock:
            source = self._current
        if media == "audio" and not source.has_audio:
            return SILENT, _Silence(self._alone)
        current, reader = source.reader(media)
        self._owners[current] = source
        if media == "video":
            return current, _Tapped(reader, self)
        return current, reader

    def release(self, current: object) -> None:
        if current is SILENT:
            return
        owner = self._owners.get(current)
        if owner is not None:
            owner.release(current)


@final
class _Tapped:
    """A video reader that shows the switch's tap each payload it yields."""

    def __init__(self, reader: PacketReader, switch: SourceSwitch) -> None:
        self._reader = reader
        self._switch = switch

    def iter_timed(self) -> Iterator[Timed[VideoPayload]]:
        for item in self._reader.iter_timed():
            tap = self._switch.tap
            if tap is not None:
                tap(item)
            yield item
