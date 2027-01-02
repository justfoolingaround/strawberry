"""Twitch's stitched-in ads: which segments of a channel's playlist are ads."""

from datetime import UTC, datetime, timedelta
from typing import final, override

import m3u8

from strawberry_remote.ext.streamproxy.playlist import SegmentFilter
from strawberry_remote.ext.twitch.constants import (
    AD_CLASS,
    AD_ID_PREFIX,
    AD_TITLE,
    PREFETCH_TAG,
)


def _window(
    start: str | None, seconds: float | None
) -> tuple[datetime, datetime] | None:
    if start is None or seconds is None:
        return None
    try:
        begin = datetime.fromisoformat(start)
    except ValueError:
        return None
    if begin.tzinfo is None:
        begin = begin.replace(tzinfo=UTC)
    return begin, begin + timedelta(seconds=seconds)


def _windows(playlist: m3u8.M3U8) -> list[tuple[datetime, datetime]]:
    found: list[tuple[datetime, datetime]] = []
    for segment in playlist.segments:
        for item in segment.dateranges or []:
            if item.class_ != AD_CLASS and not item.id.startswith(AD_ID_PREFIX):
                continue
            window = _window(item.start_date, item.duration)
            if window is not None:
                found.append(window)
    return found


def is_ad(segment: m3u8.Segment, windows: list[tuple[datetime, datetime]]) -> bool:
    """Whether Twitch marked this segment as part of an ad break."""
    if segment.title is not None and AD_TITLE in segment.title:
        return True
    moment = segment.current_program_date_time
    if moment is None:
        return False
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return any(begin <= moment < end for begin, end in windows)


@final
class TwitchAds(SegmentFilter):
    """Leaves ad segments out, as streamlink's Twitch plugin does; with `cut`
    off it only announces the segments being made."""

    def __init__(self, *, cut: bool = True) -> None:
        self._cut: bool = cut

    @override
    def unwanted(self, playlist: m3u8.M3U8) -> frozenset[int]:
        if not self._cut:
            return frozenset()
        windows = _windows(playlist)
        return frozenset(
            at
            for at, segment in enumerate(playlist.segments)
            if is_ad(segment, windows)
        )

    @override
    def ahead(self, text: str) -> tuple[str, ...]:
        """Segments Twitch announces before they are finished (low latency)."""
        announced = (
            line.removeprefix(PREFETCH_TAG).strip()
            for line in text.splitlines()
            if line.startswith(PREFETCH_TAG)
        )
        return tuple(announced)
