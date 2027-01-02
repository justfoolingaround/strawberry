"""Twitch page addresses, independent of the network."""

from typing import Literal
from urllib.parse import parse_qs, unquote, urlsplit

from strawberry_remote.common.models import Frozen
from strawberry_remote.ext.twitch.constants import (
    CLIP_PERIODS,
    HOSTS,
    LOGIN,
    RESERVED,
    SLUG,
)

type Collection = Literal["videos", "clips", "category"]


class Link(Frozen):
    kind: Collection | Literal["channel", "video", "clip"]
    key: str
    period: str | None = None
    """For a channel's clips: the `range=` of the address (`24hr`, `7d`, ...)."""


def _period(query: str) -> str | None:
    asked = parse_qs(query).get("range", [""])[0]
    return asked if asked in CLIP_PERIODS else None


def _tail(login: str, tail: list[str], query: str) -> Link | None:
    key = login.lower()
    match tail:
        case []:
            return Link(kind="channel", key=key)
        case ["videos"] if parse_qs(query).get("filter") == ["clips"]:
            return Link(kind="clips", key=key, period=_period(query))
        case ["videos"]:
            return Link(kind="videos", key=key)
        case ["clips"]:
            return Link(kind="clips", key=key, period=_period(query))
        case ["clip", slug] if SLUG.fullmatch(slug):
            return Link(kind="clip", key=slug)
        case _:
            return None


def parse(url: str) -> Link | None:
    """Identify supported pages, including Twitch's old game directory links."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    if parts.scheme not in ("http", "https"):
        return None
    path = unquote(parts.path.strip("/")).split("/")
    if parts.hostname == "clips.twitch.tv":
        clip = path[0]
        return (
            Link(kind="clip", key=clip)
            if len(path) == 1 and SLUG.fullmatch(clip)
            else None
        )
    if parts.hostname not in HOSTS:
        return None
    match path:
        case ["directory", "game" | "category", name]:
            slug = "-".join(name.lower().split())
            return Link(kind="category", key=slug) if SLUG.fullmatch(slug) else None
        case ["videos", video] if video.isascii() and video.isdigit():
            return Link(kind="video", key=video)
        case [login, *tail] if LOGIN.fullmatch(login) and login not in RESERVED:
            return _tail(login, tail, parts.query)
        case _:
            return None
