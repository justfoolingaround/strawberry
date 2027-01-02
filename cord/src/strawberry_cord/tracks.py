"""What to play, as track requests: media by its address, a picture as an image."""

import base64
import hashlib
import itertools
import tempfile
from pathlib import Path, PurePosixPath
from typing import Annotated, Protocol, final
from urllib.parse import unquote, urlsplit

from pydantic import Field

from strawberry_cord.base import Frozen
from strawberry_cord.constants import (
    AUTO_CODEC,
    CODECS,
    DEFAULT_CODEC,
    HTTP_SCHEMES,
    SLATE_SUFFIX,
    TEMP_PREFIX,
)
from strawberry_cord.models import (
    CodecName,
    Header,
    SubtitleFormat,
    SubtitleRequest,
    TrackRequest,
)

_ids = itertools.count(1)


class SubtitleFile(Frozen):
    """Captions read already, in any encoding; shown `offset` seconds later."""

    data: Annotated[bytes, Field(repr=False)]
    format: SubtitleFormat
    offset: float = 0.0


class SubtitleStream(Frozen):
    """A text subtitle stream inside the media, by its index there (as a probe says)."""

    index: int
    offset: float = 0.0


type Subtitles = SubtitleFile | SubtitleStream


class Media(Frozen):
    """Something the player opens: a local path or an http(s) URL (with its sound
    apart, if the lookup gave two)."""

    url: Annotated[str, Field(repr=False)]
    audio_url: Annotated[str | None, Field(repr=False)] = None
    headers: Annotated[tuple[Header, ...], Field(repr=False)] = ()
    audio_headers: Annotated[tuple[Header, ...], Field(repr=False)] = ()
    title: str | None = None
    live: bool = False
    start: float = 0.0
    duration: float | None = None
    sound: bool = True
    subtitles: Subtitles | None = None

    @property
    def seekable(self) -> bool:
        return not self.live


class Picture(Protocol):
    """A still shown in place of media (a slate): PNG bytes, drawn when asked."""

    @property
    def title(self) -> str | None: ...

    def render(self) -> bytes: ...


class Still(Frozen):
    """A picture that never changes."""

    png: Annotated[bytes, Field(repr=False)]
    title: str | None = None

    def render(self) -> bytes:
        return self.png


type Playable = Media | Picture


def next_track_id() -> str:
    """A fresh id for a track request, unique within this process."""
    return f"t{next(_ids)}"


def is_url(address: str) -> bool:
    return urlsplit(address).scheme.lower() in HTTP_SCHEMES


def locate(address: str) -> str:
    """An http(s) URL as it is; anything else as an absolute local path."""
    if is_url(address):
        return address
    return str(Path(address.removeprefix("file://")).expanduser().resolve())


def title_of(address: str) -> str:
    """A name for the log and the player: the file name, never a query string."""
    if not is_url(address):
        return Path(address).name
    parts = urlsplit(address)
    return unquote(PurePosixPath(parts.path).name) or parts.hostname or ""


def media(address: str, **fields: str | float | bool | None) -> Media:
    """`address` (a path or an http(s) URL) as `Media`, titled by its file name."""
    _ = fields.setdefault("title", title_of(address))
    return Media.model_validate({"url": address, **fields})


def codec_name(name: str) -> CodecName:
    """The codec to ask the player for; "auto" is H.264 (nothing negotiates)."""
    wanted = name.strip().upper()
    if wanted == AUTO_CODEC.upper():
        return DEFAULT_CODEC
    for codec in CODECS:
        if codec == wanted:
            return codec
    raise ValueError(f"unknown codec {name!r}: one of {', '.join(CODECS)}")


def subtitle_request(subtitles: Subtitles | None) -> SubtitleRequest | None:
    """Subtitles as the player is asked for them."""
    match subtitles:
        case SubtitleFile(data=data, format=kind, offset=offset):
            text = base64.b64encode(data).decode("ascii")
            return SubtitleRequest(data=text, format=kind, offset=offset)
        case SubtitleStream(index=index, offset=offset):
            return SubtitleRequest(stream=index, offset=offset)
        case None:
            return None


def media_request(
    item: Media, *, start: float | None = None, loop: bool = False, audio: bool = True
) -> TrackRequest:
    """A media track, from `start` (else where the item says it starts)."""
    begin = item.start if start is None else start
    separate = item.audio_url if item.audio_url != item.url else None
    return TrackRequest(
        kind="media",
        id=next_track_id(),
        title=item.title,
        url=locate(item.url),
        headers=item.headers,
        audio_url=None if separate is None else locate(separate),
        audio_headers=item.audio_headers if separate is not None else (),
        start=0.0 if item.live else max(0.0, begin),
        live=item.live,
        latency="edge" if item.live else "relaxed",
        loop=loop and not item.live,
        audio=audio and item.sound,
        subtitles=subtitle_request(item.subtitles),
    )


@final
class SlateImages:
    """Pictures, kept in a private folder until the player lets go of them."""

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

    def request(self, title: str | None, picture: bytes) -> tuple[TrackRequest, bool]:
        """An image track that loops `picture`; whether it differs from the last one."""
        resource, path, fresh = self.write(picture)
        track = TrackRequest(
            kind="image",
            id=next_track_id(),
            title=title,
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


def describe(item: Playable) -> str:
    """What kind of thing is playing, for the log (never its address)."""
    if isinstance(item, Media):
        return "a live stream" if item.live else "a media item"
    return "a picture"
