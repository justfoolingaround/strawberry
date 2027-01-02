"""`invoke_source_stream`, as the older pacing tests call it, on a `Track`.

Those tests are about the loop's behaviour (restarts, lag reporting, not
free-running a backlog) and hand it sources that yield bare payloads and a
`send(conn, payload)` function. This adapts that shape onto the real `Track`,
with no timestamps so the counted-interval path is what is exercised.
"""

import threading
from collections.abc import Callable, Iterator
from typing import TYPE_CHECKING, Protocol, cast

from strawberry_remote.core.media.frames import Media, Timed
from strawberry_remote.core.playback import (
    MediaGate,
    MediaSink,
    PlaybackControls,
    Timeline,
    Track,
)

if TYPE_CHECKING:
    from strawberry_remote.core.playback.sinks import SendConnection
    from strawberry_remote.core.playback.switch import SourceSwitch


class _BareReader(Protocol):
    def iter_packets(self) -> Iterator[object]: ...


class BareSource(Protocol):
    """What the older tests' sources are: readers of bare payloads."""

    def reader(self, media: str) -> tuple[object, _BareReader]: ...

    def release(self, current: object) -> None: ...


class _Untimed:
    def __init__(self, reader: _BareReader) -> None:
        self._reader: _BareReader = reader

    def iter_timed(self) -> Iterator[Timed[object]]:
        for payload in self._reader.iter_packets():
            yield Timed(None, payload)


class _Switch:
    """Stands in for `SourceSwitch`, which is all `Track` asks of its source."""

    def __init__(self, source: BareSource) -> None:
        self._source: BareSource = source

    def reader(self, media: str) -> tuple[object, _Untimed]:
        current, reader = self._source.reader(media)
        return current, _Untimed(reader)

    def release(self, current: object) -> None:
        self._source.release(current)


class _FnSink(MediaSink[object]):
    def __init__(
        self, conn: object, media: Media, send: Callable[[object, object], None]
    ) -> None:
        super().__init__(cast("SendConnection", conn))
        self.media = media
        self._send = send

    def begin_run(self, run_start: float) -> None:
        del run_start

    def send(self, payload: object, pts: float) -> None:
        del pts
        self._send(self.conn, payload)


def invoke_source_stream(
    source: BareSource,
    conn: object,
    media: Media,
    send: Callable[[object, object], None],
    in_between_delay: float,
    pause_event: threading.Event | None = None,
    timeline: Timeline | None = None,
    gate: MediaGate | None = None,
    stop: threading.Event | None = None,
) -> None:
    timeline = timeline if timeline is not None else Timeline()
    controls = PlaybackControls(timeline, pause_event, stop)
    Track(
        cast("SourceSwitch", cast("object", _Switch(source))),
        _FnSink(conn, media, send),
        timeline,
        controls,
        interval=in_between_delay,
        gate=gate,
    ).run()
