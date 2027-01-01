"""What the stream is announced and encoded as, from the settings.

Pure policy: sizes, rates and bitrates, and how "auto" grows to fit an item.
"""

from strawberry.app.models import Settings
from strawberry.app.quality.constants import (
    AUTO_LIMIT,
    AUTO_START,
    FALLBACK_FPS,
    FALLBACK_RESOLUTION,
    GROWN_HIGH_FPS,
    GROWN_LOW_FPS,
    HIGH_FPS_BITRATE_FACTOR,
    HIGH_FPS_THRESHOLD,
    LOW_FPS_BITRATE_FACTOR,
    MID_FPS_THRESHOLD,
    RATE_SLACK,
    RESOLUTIONS,
)
from strawberry.core.media.accel import SOFTWARE
from strawberry.core.media.codecs.specs import VIDEO_CODECS
from strawberry.core.media.encode.constants import PEAK_BITRATE_FACTOR
from strawberry.core.media.probe import Qualified, Recommendation
from strawberry.core.media.source import ProbedVideo, VideoPlan
from strawberry.core.media.source.constants import REMUX_RATE_TOLERANCE
from strawberry.core.media.source.passthrough import passes_through


def codec_names() -> list[str]:
    return sorted(VIDEO_CODECS)


def _fps_bitrate_factor(fps: int) -> float:
    if fps >= HIGH_FPS_THRESHOLD:
        return HIGH_FPS_BITRATE_FACTOR
    if fps >= MID_FPS_THRESHOLD:
        return 1.0
    return LOW_FPS_BITRATE_FACTOR


def within(
    caps: Recommendation | None, size: tuple[int, int, int]
) -> tuple[int, int, int]:
    """`size` cut down to what the device keeps up with, its rate first."""
    width, height, fps = size
    if caps is None:
        return size
    point = caps.best(fps)
    if point is None:
        floor_w, floor_h, _ = RESOLUTIONS[FALLBACK_RESOLUTION]
        return min(width, floor_w), min(height, floor_h), min(fps, FALLBACK_FPS)
    return min(width, point.width), min(height, point.height), min(fps, point.fps)


def _auto_within(
    settings: Settings, caps: Recommendation | None, size: tuple[int, int, int]
) -> tuple[int, int, int]:
    """Only what "auto" chose is cut down, to what was measured beside the explicit
    choice: a chosen 1080p gets the rate measured at 1080p, not 720p's 60."""
    width, height, fps = size
    if caps is None:
        return size
    auto_size, auto_rate = settings.resolution == "auto", settings.fps == "auto"
    if auto_size and auto_rate:
        return within(caps, size)
    if auto_size:
        fitted_w, fitted_h, _ = within(caps, size)
        return fitted_w, fitted_h, fps
    if auto_rate:
        return width, height, min(fps, _rate_at(caps, height))
    return size


def _rate_at(caps: Recommendation, height: int) -> int:
    """The highest rate measured at `height` or taller; else the lowest measured."""
    tall = [q.point.fps for q in caps.qualified if q.point.height >= height]
    if tall:
        return max(tall)
    return min((q.point.fps for q in caps.qualified), default=FALLBACK_FPS)


def stream_plan(
    settings: Settings,
    floor: tuple[int, int, int] | None = None,
    caps: Recommendation | None = None,
    through: tuple[int, int, int] | None = None,
) -> VideoPlan:
    """What the stream is announced and encoded as, from the settings and
    what the device keeps up with (`caps`); `through` is an item passed through."""
    if through is not None and settings.resolution == settings.fps == "auto":
        rate = point_bitrate(*through)
        return VideoPlan(*through, rate, int(rate * PEAK_BITRATE_FACTOR))
    start_w, start_h, start_fps = floor or AUTO_START
    if settings.resolution == "auto":
        width, height = start_w, start_h
    else:
        width, height, _ = RESOLUTIONS[settings.resolution]
    fps = start_fps if settings.fps == "auto" else int(settings.fps)
    width, height, fps = _auto_within(settings, caps, (width, height, fps))
    bitrate = point_bitrate(width, height, fps)
    return VideoPlan(width, height, fps, bitrate, int(bitrate * PEAK_BITRATE_FACTOR))


def passthrough_point(
    settings: Settings, video: ProbedVideo, codec: str
) -> tuple[int, int, int] | None:
    """The stream's size and rate for sending `video`'s pictures as they are (no
    decode, no encode, whatever the device), or None if they cannot be."""
    if settings.resolution != "auto" or settings.fps != "auto":
        return None
    low, high = GROWN_LOW_FPS, GROWN_HIGH_FPS
    fps = next((f for f in (low, high) if video.fps <= f * REMUX_RATE_TOLERANCE), 0)
    limit_w, limit_h, _ = AUTO_LIMIT
    if not (video.fps > 0 and fps and video.width <= limit_w):
        return None
    if video.height > limit_h:
        return None
    budget = point_bitrate(video.width, video.height, fps)
    if not passes_through(
        video.codec, video.b_frames, video.bit_rate, codec, budget, video.pixel_format
    ):
        return None
    return video.width, video.height, fps


def point_bitrate(width: int, height: int, fps: int) -> int:
    """The bitrate a stream of this size and rate is encoded at."""
    del width  # the table goes by height; the width only follows the picture
    rows = sorted((h, b) for _, h, b in RESOLUTIONS.values())
    base = next((b for h, b in rows if h >= height), rows[-1][1])
    return int(base * _fps_bitrate_factor(fps))


def grow_floor(
    settings: Settings,
    floor: tuple[int, int, int] | None,
    native: tuple[int, int, float],
    caps: Recommendation | None = None,
) -> tuple[int, int, int] | None:
    """The floor "auto" needs for an item of `native` size and rate, or None if
    the stream as it is already carries it. It stays within `caps`: on a device
    that makes 720p60 and 1080p30, a 60 fps item gets 720p60."""
    have_w, have_h, have_fps = _auto_within(settings, caps, floor or AUTO_START)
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
    grown = _auto_within(settings, caps, (want_w, want_h, want_fps))
    if settings.resolution == "auto" and settings.fps == "auto":
        grown = _from_source(caps, native, grown)
    return grown if grown != (have_w, have_h, have_fps) else None


def _sent_whole(native: tuple[int, int, float], size: tuple[int, int, int]) -> bool:
    """Whether a source of `native` size and rate goes out as `size` unscaled and
    at its own rate (a 59.94 fps source is sent whole at 60)."""
    width, height, rate = native
    return width <= size[0] and height <= size[1] and rate <= size[2] + RATE_SLACK


def _covers(measured: Qualified, native: tuple[int, int, float]) -> bool:
    """Whether a conversion the survey measured speaks for a source this big: it
    was measured on one at least as wide, tall and fast (none, if it says not)."""
    source = measured.source
    if source is None:
        return False
    width, height, rate = native
    return (
        width <= source.width
        and height <= source.height
        and rate <= source.fps + RATE_SLACK
    )


def measured_move(
    caps: Recommendation | None,
    native: tuple[int, int, float],
    size: tuple[int, int, int],
) -> Qualified | None:
    """How the survey made `size` from a source bigger than it, if it did, from
    one at least as big as this one: the decoder and encoder for that item
    (scaling or rate cuts move the work). A 4K source is not a 1080p one."""
    if caps is None or _sent_whole(native, size):
        return None
    return next(
        (
            q
            for q in caps.transitions
            if (q.point.width, q.point.height, q.point.fps) == size
            and _covers(q, native)
        ),
        None,
    )


def measured_pair(
    caps: Recommendation | None,
    native: tuple[int, int, float] | None,
    size: tuple[int, int, int],
) -> tuple[str, str] | None:
    """The (decoder, encoder) the survey qualified for an item of `native` size
    sent as `size`, when no conversion of one that big was measured: the pair
    measured at `size` itself, not one that only kept up elsewhere. A bigger
    source decodes in software then: nothing says the hardware keeps up."""
    if caps is None:
        return None
    measured = next(
        (
            q
            for q in caps.qualified
            if (q.point.width, q.point.height, q.point.fps) == size
        ),
        None,
    )
    if measured is None:
        return None
    if native is not None and not _sent_whole(native, size):
        return SOFTWARE, measured.encoder
    return measured.decoder, measured.encoder


def _from_source(
    caps: Recommendation | None,
    native: tuple[int, int, float],
    size: tuple[int, int, int],
) -> tuple[int, int, int]:
    """`size`, or for a bigger source the largest point made from a big one: a Pi
    falls behind making 720p60 from 1080p60, and keeps up making 1080p30."""
    if caps is None or not caps.transitions or _sent_whole(native, size):
        return size
    if measured_move(caps, native, size) is not None:
        return size
    covering = [q for q in caps.transitions if _covers(q, native)]
    if covering:
        best = max(
            covering,
            key=lambda q: (q.point.width * q.point.height * q.point.fps, -q.cores),
        )
    else:
        # Bigger than anything measured: nothing says what keeps up, so the least
        # the survey asked of a big source, rather than what it asked of none.
        best = min(
            caps.transitions,
            key=lambda q: (q.point.width * q.point.height * q.point.fps, q.cores),
        )
    return best.point.width, best.point.height, best.point.fps


def settings_plan(settings: Settings) -> tuple[object, ...]:
    """What decides the stream's size and rate (it is changed in place)."""
    return (settings.resolution, settings.fps)


def stage_key(settings: Settings) -> tuple[object, ...]:
    return (
        settings.mode,
        settings.codec,
        settings.profile,
        settings.hardware,
    )


def max_height(settings: Settings, caps: Recommendation | None = None) -> int:
    """The tallest picture worth fetching: no more than will be sent."""
    if settings.resolution != "auto":
        return RESOLUTIONS[settings.resolution][1]
    if caps is None:
        return AUTO_LIMIT[1]
    if not caps.qualified:
        return RESOLUTIONS[FALLBACK_RESOLUTION][1]
    return max(q.point.height for q in caps.qualified)
