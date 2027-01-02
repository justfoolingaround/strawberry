"""The app's sources as track requests: a stream as media, a slate as a picture."""

import hashlib
import io
import itertools
import tempfile
from pathlib import Path
from typing import final
from urllib.parse import urlsplit

from strawberry_cord.constants import (
    HTTP_SCHEMES,
    SLATE_SUFFIX,
    TEMP_PREFIX,
)
from strawberry_cord.models import TrackRequest

from strawberry_remote.common.logs import get_logger
from strawberry_remote.core.media.source import Source
from strawberry_remote.core.media.source.slate import SlateSource
from strawberry_remote.core.media.source.types import MediaSource
from strawberry_remote.core.media.typed_av import image_of
from strawberry_remote.straw.constants import SLATE_DRAW_AT, SLATE_FORMAT

logger = get_logger("link.tracks")

_ids = itertools.count(1)


class NotRemotelyPlayable(TypeError):
    """A source the player cannot be told about: it has no address or picture."""


def next_track_id() -> str:
    """A fresh id for a track request, unique within this process."""
    return f"t{next(_ids)}"


def locate(address: str) -> str:
    """An http(s) URL as it is; anything else as an absolute local path."""
    if urlsplit(address).scheme.lower() in HTTP_SCHEMES:
        return address
    return str(Path(address.removeprefix("file://")).expanduser().resolve())


def media_request(
    source: Source, *, start: float = 0.0, loop: bool = False, audio: bool = True
) -> TrackRequest:
    """A located (or local) source as a media track, from where its lookup points."""
    opened = source.opened
    live = not source.seekable
    separate = opened.audio if opened.audio and opened.audio != opened.video else None
    return TrackRequest(
        kind="media",
        id=next_track_id(),
        title=source.title,
        url=locate(opened.video),
        audio_url=None if separate is None else locate(separate),
        start=0.0 if live else max(0.0, start),
        live=live,
        latency="edge" if live else "relaxed",
        loop=loop and not live,
        audio=audio and source.has_audio,
    )


def render_slate(slate: SlateSource) -> bytes:
    """The slate's picture as it is drawn now, as PNG bytes."""
    plan = slate.plan()
    frame = slate.draw(SLATE_DRAW_AT, plan.width, plan.height)
    out = io.BytesIO()
    image_of(frame).save(out, format=SLATE_FORMAT)
    return out.getvalue()


@final
class SlateImages:
    """Pictures of slates, kept in a private folder until the player lets go."""

    def __init__(self) -> None:
        self._folder = tempfile.TemporaryDirectory(prefix=TEMP_PREFIX)
        self._names = itertools.count(1)
        self._files: dict[str, Path] = {}
        self._last: tuple[str, str] | None = None

    @property
    def folder(self) -> Path:
        return Path(self._folder.name)

    def write(self, picture: bytes) -> tuple[str, Path, bool]:
        """Keep `picture`: its resource id, its path, and whether it is new."""
        digest = hashlib.sha256(picture).hexdigest()
        last = self._last
        if last is not None and last[0] == digest and last[1] in self._files:
            return last[1], self._files[last[1]], False
        resource = f"slate-{next(self._names)}"
        path = self.folder / f"{resource}{SLATE_SUFFIX}"
        partial = path.with_suffix(".part")
        _ = partial.write_bytes(picture)
        _ = partial.replace(path)
        self._files[resource] = path
        self._last = (digest, resource)
        return resource, path, True

    def request(self, slate: SlateSource, picture: bytes) -> tuple[TrackRequest, bool]:
        """An image track that loops `picture`; whether it differs from the last one."""
        resource, path, fresh = self.write(picture)
        track = TrackRequest(
            kind="image",
            id=next_track_id(),
            title=slate.title,
            url=str(path),
            loop=True,
            audio=False,
            resource_id=resource,
        )
        return track, fresh

    def release(self, resource: str) -> None:
        """The player no longer reads `resource`: delete it, unless it is the newest."""
        if self._last is not None and self._last[1] == resource:
            return
        path = self._files.pop(resource, None)
        if path is not None:
            path.unlink(missing_ok=True)

    def close(self) -> None:
        self._files.clear()
        self._last = None
        self._folder.cleanup()


def describe(source: MediaSource) -> str:
    """What kind of thing a source is, for the log (never its address)."""
    if isinstance(source, SlateSource):
        return "a slate"
    if isinstance(source, Source):
        return "a live stream" if not source.seekable else "a media item"
    return type(source).__name__


def playable(source: MediaSource) -> Source | SlateSource:
    """`source` as one of the kinds the player can be given, or refuse it."""
    if isinstance(source, (Source, SlateSource)):
        return source
    raise NotRemotelyPlayable(
        f"{type(source).__name__} cannot be played by Straw Player"
    )
