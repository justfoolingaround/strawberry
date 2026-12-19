"""What the stream is announced and encoded as, from the settings.

Pure policy: sizes, rates and bitrates, and how "auto" grows to fit an item.
"""

from strawberry.app.models import Settings
from strawberry.app.quality.constants import (
    AUTO_LIMIT,
    AUTO_START,
    GROWN_HIGH_FPS,
    GROWN_LOW_FPS,
    HIGH_FPS_BITRATE_FACTOR,
    HIGH_FPS_THRESHOLD,
    LOW_FPS_BITRATE_FACTOR,
    MID_FPS_THRESHOLD,
    RESOLUTIONS,
)
from strawberry.core.media.codecs.specs import VIDEO_CODECS
from strawberry.core.media.encode.constants import PEAK_BITRATE_FACTOR
from strawberry.core.media.source import VideoPlan


def codec_names() -> list[str]:
    return sorted(VIDEO_CODECS)


def _fps_bitrate_factor(fps: int) -> float:
    if fps >= HIGH_FPS_THRESHOLD:
        return HIGH_FPS_BITRATE_FACTOR
    if fps >= MID_FPS_THRESHOLD:
        return 1.0
    return LOW_FPS_BITRATE_FACTOR


def stream_plan(
    settings: Settings, floor: tuple[int, int, int] | None = None
) -> VideoPlan:
    """What the stream is announced and encoded as, from the settings."""
    start_w, start_h, start_fps = floor or AUTO_START
    if settings.resolution == "auto":
        width, height = start_w, start_h
    else:
        width, height, _ = RESOLUTIONS[settings.resolution]
    fps = start_fps if settings.fps == "auto" else int(settings.fps)
    rows = sorted((h, b) for _, h, b in RESOLUTIONS.values())
    base = next((b for h, b in rows if h >= height), rows[-1][1])
    bitrate = int(base * _fps_bitrate_factor(fps))
    return VideoPlan(width, height, fps, bitrate, int(bitrate * PEAK_BITRATE_FACTOR))


def grow_floor(
    settings: Settings,
    floor: tuple[int, int, int] | None,
    native: tuple[int, int, float],
) -> tuple[int, int, int] | None:
    """The floor "auto" needs for an item of `native` size and rate, or None if
    the stream as it is already carries it."""
    have_w, have_h, have_fps = floor or AUTO_START
    width, height, rate = native
    want_w = (
        min(max(have_w, width), AUTO_LIMIT[0])
        if settings.resolution == "auto"
        else have_w
    )
    want_h = (
        min(max(have_h, height), AUTO_LIMIT[1])
        if settings.resolution == "auto"
        else have_h
    )
    want_fps = (
        max(have_fps, GROWN_HIGH_FPS if rate >= HIGH_FPS_THRESHOLD else GROWN_LOW_FPS)
        if settings.fps == "auto"
        else have_fps
    )
    grown = (want_w, want_h, want_fps)
    return grown if grown != (have_w, have_h, have_fps) else None


def settings_plan(settings: Settings) -> tuple[object, ...]:
    """What decides the stream's size and rate (it is changed in place)."""
    return (settings.resolution, settings.fps)


def stage_key(settings: Settings) -> tuple[object, ...]:
    return (
        settings.mode,
        settings.codec,
        settings.profile,
    )


def max_height(settings: Settings) -> int:
    """The tallest picture worth fetching: no more than will be sent."""
    if settings.resolution == "auto":
        return AUTO_LIMIT[1]
    return RESOLUTIONS[settings.resolution][1]
