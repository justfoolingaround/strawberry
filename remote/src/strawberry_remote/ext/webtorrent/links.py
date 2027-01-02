"""Torrent links: which file of the torrent a link means, and which files are media."""

from pathlib import PurePosixPath
from urllib.parse import parse_qsl, unquote, urlsplit, urlunsplit

from strawberry_remote.common.logs import get_logger
from strawberry_remote.common.models import Frozen
from strawberry_remote.ext.webtorrent import names
from strawberry_remote.ext.webtorrent.constants import (
    MEDIA_SUFFIXES,
    SELECT,
    SELECTION_LIMIT,
)
from strawberry_remote.ext.webtorrent.engines import TorrentFile

logger = get_logger("ext.webtorrent")


class TorrentLink(Frozen):
    """A torrent address and its optional BEP 53 file selection."""

    base: str
    """The link with no file selection: what the engine opens."""
    select: tuple[int, ...] | None
    """The files named, or None for the whole torrent."""
    name: str | None
    """The magnet's `dn=` (display name), if it has one."""

    def __init__(
        self, base: str, select: tuple[int, ...] | None, name: str | None
    ) -> None:
        fields: dict[str, object] = dict(base=base, select=select, name=name)
        super().__init__(**fields)


def _numbers(text: str) -> tuple[int, ...]:
    """File numbers and ranges, at most the limit: a short link cannot ask for more."""
    found: dict[int, None] = {}
    for part in text.split(","):
        first, dash, last = part.strip().partition("-")
        try:
            low = int(first)
            high = int(last) if dash else low
        except ValueError:
            logger.debug("ignored invalid torrent file selection")
            continue
        stop = min(high, low + SELECTION_LIMIT - len(found) - 1)
        found.update(dict.fromkeys(range(low, stop + 1)))
        if stop < high:
            logger.warning(
                "torrent file selection names more than {} files; ignored the rest",
                SELECTION_LIMIT,
            )
            break
    return tuple(found)


def parse(link: str) -> TorrentLink:
    """Remove file selection while preserving other link parameters."""
    parts = urlsplit(link)
    magnet = parts.scheme == "magnet"
    holder = parts.query if magnet else parts.fragment
    pairs = holder.split("&") if holder else []
    chosen = next(
        (p.partition("=")[2] for p in pairs if p.partition("=")[0] == SELECT), None
    )
    kept = "&".join(p for p in pairs if p.partition("=")[0] != SELECT)
    if magnet:
        base = urlunsplit((parts.scheme, parts.netloc, parts.path, kept, ""))
    else:
        base = urlunsplit((parts.scheme, parts.netloc, parts.path, parts.query, kept))
    name = None
    if magnet:
        name = next((v for k, v in parse_qsl(holder) if k == "dn"), None)
    return TorrentLink(
        base=base, select=_numbers(unquote(chosen)) if chosen else None, name=name
    )


def select_one(base: str, index: int) -> str:
    """`base` narrowed to one file: a link that stands alone."""
    parts = urlsplit(base)
    if parts.scheme == "magnet":
        query = (
            f"{parts.query}&{SELECT}={index}" if parts.query else f"{SELECT}={index}"
        )
        return urlunsplit((parts.scheme, parts.netloc, parts.path, query, ""))
    fragment = (
        f"{parts.fragment}&{SELECT}={index}" if parts.fragment else f"{SELECT}={index}"
    )
    return urlunsplit((parts.scheme, parts.netloc, parts.path, parts.query, fragment))


def is_media(file: TorrentFile) -> bool:
    """Check the file suffix against supported media formats."""
    return PurePosixPath(file.path).suffix.lower() in MEDIA_SUFFIXES


def title_of(file: TorrentFile) -> str:
    """What a file is called in a list: its release name, read as a person would."""
    return names.readable(file.path)
