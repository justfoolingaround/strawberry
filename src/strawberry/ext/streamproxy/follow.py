"""A live HLS playlist followed as streamlink follows it: which segments come next."""

from dataclasses import dataclass
from datetime import UTC
from urllib.parse import urljoin

import m3u8

from strawberry.ext.streamproxy.playlist import SegmentFilter


@dataclass(frozen=True)
class Init:
    """The init section (fragmented MP4 headers) that segments after it need."""

    address: str
    span: str | None = None
    """An HTTP `Range` value when the section is part of a larger file."""


@dataclass(frozen=True)
class Piece:
    """One segment to send."""

    number: int
    """Its media sequence number: the same while it is announced and once listed,
    even when its address changes (Twitch's fragmented MP4)."""
    address: str
    seconds: float
    captured: float | None
    """Unix time its first moment was captured, when the playlist says."""
    init: Init | None = None
    """What has to go out before it, for fragmented MP4."""


@dataclass(frozen=True)
class Next:
    """What one look at a live playlist says to do."""

    fresh: tuple[Piece, ...]
    """Segments to send, oldest first."""
    newest: int | None
    """The newest segment number kept or sent; the next look sends only later ones
    (cut ones count once a long break is passed whole)."""
    listed: int
    """How many segments the playlist offers that are not cut."""
    ended: bool
    """The playlist says the stream is over."""
    held: bool
    """Everything it offers was cut (an ad break is running)."""
    reload: float
    """Seconds after this look began to look again."""


def followable(text: str) -> bool:
    """A media playlist, which can be sent as one stream; a variant list cannot."""
    return not m3u8.loads(text).is_variant


def next_segments(
    text: str,
    base: str,
    newest: int | None,
    *,
    segments: SegmentFilter | None,
    edge: int,
) -> Next:
    """The segments of `text` (the playlist at `base`) numbered after `newest`.

    The first look (`newest` None) starts `edge` segments from the end. What a source
    cuts is never sent; what it announces ahead is, once a real segment is kept."""
    playlist = m3u8.loads(text)
    unwanted = frozenset[int]() if segments is None else segments.unwanted(playlist)
    first = int(playlist.media_sequence or 0)
    kept = [
        Piece(
            first + at,
            urljoin(base, s.uri or ""),
            s.duration or 0.0,
            _captured(s),
            _init(s, base),
        )
        for at, s in enumerate(playlist.segments)
        if at not in unwanted
    ]
    last_cut = len(playlist.segments) - 1 in unwanted
    if segments is not None and kept and not last_cut:
        for address in segments.ahead(text):
            last = kept[-1]
            after = None if last.captured is None else last.captured + last.seconds
            kept.append(
                Piece(
                    last.number + 1,
                    urljoin(base, address),
                    last.seconds,
                    after,
                    last.init,
                )
            )
    wanted = kept[-edge:] if newest is None else [p for p in kept if p.number > newest]
    fresh = tuple(wanted)
    numbers = [p.number for p in kept[-1:]]
    if newest is not None:
        numbers.append(newest)
    durations = [s.duration for s in playlist.segments if s.duration]
    target = float(playlist.target_duration or 0) or (
        durations[-1] if durations else 1.0
    )
    return Next(
        fresh=fresh,
        newest=max(numbers) if numbers else None,
        listed=len(kept),
        ended=bool(playlist.is_endlist),
        held=not kept and bool(unwanted),
        reload=float(durations[-1]) if fresh and durations else target / 2,
    )


def _init(segment: m3u8.Segment, base: str) -> Init | None:
    section = segment.init_section
    if section is None or not section.uri:
        return None
    return Init(urljoin(base, section.uri), _span(section.byterange))


def _span(byterange: str | None) -> str | None:
    """`length@offset` from a playlist as an HTTP range (the offset defaults to 0)."""
    if not byterange:
        return None
    length, _, offset = byterange.partition("@")
    start = int(offset or 0)
    return f"bytes={start}-{start + int(length) - 1}"


def _captured(segment: m3u8.Segment) -> float | None:
    moment = segment.current_program_date_time
    if moment is None:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment.timestamp()
