"""Release names ("Show.S02E01.1080p.BluRay.x265-GRP") as a person would say them."""

import re
from pathlib import PurePosixPath

import anitopy

from strawberry_remote.ext.webtorrent.constants import YEAR_SUFFIX

_YEAR = re.compile(YEAR_SUFFIX)


def _number(value: object) -> int | None:
    """An episode or season as a number; ranges and oddities are not numbers."""
    return int(value) if isinstance(value, str) and value.isdigit() else None


def readable(path: str) -> str:
    """A release name as "Title · S2 E1"; the bare name if it has no title."""
    stem = PurePosixPath(path).stem
    parsed = anitopy.parse(stem) or {}
    title = parsed.get("anime_title")
    if not isinstance(title, str) or not title.strip():
        return stem
    title = _YEAR.sub(r" (\1)", title.strip())
    season, episode = (
        _number(parsed.get("anime_season")),
        _number(parsed.get("episode_number")),
    )
    if episode is None:
        return title
    marker = f"S{season} E{episode}" if season is not None else f"E{episode}"
    return f"{title} · {marker}"
