"""Choosing one muxed variant of a channel's live master playlist."""

from typing import Protocol, cast

import m3u8

from strawberry_remote.ext.twitch.constants import LOW_RATE_LIMIT


class _Rated(Protocol):
    """The FRAME-RATE attribute, which m3u8 parses but its stubs leave out."""

    frame_rate: float | None


def _rate(info: object) -> float | None:
    return cast("_Rated", info).frame_rate or None


def _fits(height: int, rate: float | None, points: tuple[tuple[int, int], ...]) -> bool:
    """Within one of the (height, fps) points, a 60 fps point taking any rate; an
    unstated rate may be 60, so only a 60 fps point takes it."""
    low = rate is not None and rate <= LOW_RATE_LIMIT
    return any(height <= top and (low or fps > LOW_RATE_LIMIT) for top, fps in points)


def pick(
    master: str, max_height: int, points: tuple[tuple[int, int], ...] = ()
) -> str | None:
    """The best picture no taller than `max_height` (else the smallest) that the device
    keeps up with, per `points`; audio-only variants never, as streamlink does."""
    sized = [
        (info.resolution[1], _rate(info), variant.uri)
        for variant in m3u8.loads(master).playlists
        if variant.uri and (info := variant.stream_info).resolution
    ]
    if not sized:
        return None
    fitting = [s for s in sized if s[0] <= max_height]
    playable = [s for s in fitting if not points or _fits(s[0], s[1], points)]
    chosen = playable or fitting
    if not chosen:
        return min(sized, key=lambda s: (s[0], s[1] or 0.0))[2]
    return max(chosen, key=lambda s: (s[0], s[1] or 0.0))[2]
