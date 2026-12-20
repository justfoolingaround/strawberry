"""HLS playlists: addresses made local, and ad segments left out."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import final
from urllib.parse import urljoin

import m3u8

from strawberry.ext.streamproxy.constants import (
    INIT_SUFFIX,
    PLAYLIST_MARK,
    PLAYLIST_SUFFIX,
    SEGMENT_SUFFIX,
)


@final
class Numbering:
    """Gives each kept segment of one playlist a number that never repeats or skips.

    Leaving segments out of a live playlist would otherwise make the player see
    the sequence jump; with these numbers it sees only new segments arriving."""

    def __init__(self) -> None:
        self._seen: dict[str, int] = {}
        self._next: int = 0

    def of(self, key: str) -> int:
        number = self._seen.get(key)
        if number is None:
            number = self._next
            self._seen[key] = number
            self._next += 1
        return number


@dataclass(frozen=True)
class Rewritten:
    text: str
    kept: int
    dropped: int


class SegmentFilter:
    """A source's say over a live playlist: which segments to leave out, and which
    are announced but not finished (so a player can sit at the live edge)."""

    def unwanted(self, playlist: m3u8.M3U8) -> frozenset[int]:
        """The positions (in `playlist.segments`) to leave out."""
        _ = playlist
        return frozenset()

    def ahead(self, text: str) -> tuple[str, ...]:
        """Addresses of segments announced in `text` that are still being made; only
        a followed stream sends them (ffmpeg's own reader falls behind on them)."""
        _ = text
        return ()


def is_playlist(text: bytes) -> bool:
    """Whether a response body is an HLS playlist."""
    return text.lstrip().startswith(PLAYLIST_MARK)


def rewrite(
    text: str,
    base: str,
    local: Callable[[str, str], str],
    numbering: Numbering | None = None,
    *,
    segments: SegmentFilter | None = None,
    keep_all: bool = False,
) -> Rewritten:
    """`text` (the playlist at `base`) with every address pointing at `local(address)`.

    A media playlist also loses what `segments` rejects; `numbering` keeps the
    sequence a live playlist shows the player unbroken."""
    playlist = m3u8.loads(text)

    def point(uri: str | None, suffix: str) -> str | None:
        return None if uri is None else local(urljoin(base, uri), suffix)

    for item in (*playlist.media, *playlist.playlists, *playlist.iframe_playlists):
        item.uri = point(item.uri, PLAYLIST_SUFFIX)
    for part in playlist.segment_map:
        part.uri = point(part.uri, INIT_SUFFIX)
    for key in playlist.keys:
        if key is not None:
            key.uri = point(key.uri, "")
    for segment in playlist.segments:
        if segment.key is not None and not _is_listed(segment.key, playlist):
            segment.key.uri = point(segment.key.uri, "")
        if segment.init_section is not None and not _is_listed(
            segment.init_section, playlist
        ):
            segment.init_section.uri = point(segment.init_section.uri, INIT_SUFFIX)

    unwanted = (
        frozenset[int]()
        if segments is None or keep_all
        else segments.unwanted(playlist)
    )
    kept: list[m3u8.Segment] = []
    dropped = 0
    after_cut = False
    for position, segment in enumerate(playlist.segments):
        if position in unwanted:
            dropped += 1
            after_cut = True
            continue
        absolute = urljoin(base, segment.uri or "")
        segment.uri = local(absolute, SEGMENT_SUFFIX)
        if after_cut:
            segment.discontinuity = True
            after_cut = False
        kept.append(segment)
        if numbering is not None and len(kept) == 1:
            playlist.media_sequence = numbering.of(absolute)
        elif numbering is not None:
            _ = numbering.of(absolute)
    playlist.segments[:] = kept
    return Rewritten(playlist.dumps(), kept=len(kept), dropped=dropped)


def _is_listed(part: object, playlist: m3u8.M3U8) -> bool:
    """Whether `part` was already handled as one of the playlist's own lists."""
    return any(part is other for other in (*playlist.keys, *playlist.segment_map))
