"""Reading a search results page."""

from typing import Final

from selectolax.lexbor import LexborHTMLParser

from strawberry_remote.common.models import Frozen
from strawberry_remote.ext.pornhub.constants import (
    RESULT_ITEM,
    THUMBNAIL_ATTRIBUTES,
    VIEW_URL,
)

SECONDS_PER_STEP: Final = 60
"""Minutes and hours are sixty of the unit below them."""


class Result(Frozen):
    """One video a search page lists."""

    url: str
    title: str
    thumbnail: str | None
    duration: float | None
    channel: str | None


def seconds_of(text: str) -> float | None:
    """ "10:24" or "1:02:03" as seconds; None for anything else."""
    total = 0
    for part in text.strip().split(":"):
        if not part.isdigit():
            return None
        total = total * SECONDS_PER_STEP + int(part)
    return float(total)


def parse_results(html: str) -> list[Result]:
    """The videos on a search page, in page order; an item without a key is skipped."""
    found: list[Result] = []
    for item in LexborHTMLParser(html).css(RESULT_ITEM):
        key = item.attributes.get("data-video-vkey")
        link = item.css_first("a.linkVideoThumb")
        title = (link.attributes.get("title") if link is not None else None) or ""
        if not key or not title.strip():
            continue
        picture = item.css_first("img")
        thumbnail = next(
            (
                picture.attributes[name]
                for name in THUMBNAIL_ATTRIBUTES
                if picture is not None and picture.attributes.get(name)
            ),
            None,
        )
        length = item.css_first("var.duration")
        owner = item.css_first(".usernameWrap a")
        found.append(
            Result(
                url=VIEW_URL.format(key),
                title=title.strip(),
                thumbnail=thumbnail or None,
                duration=seconds_of(length.text()) if length is not None else None,
                channel=(owner.text().strip() or None) if owner is not None else None,
            )
        )
    return found
