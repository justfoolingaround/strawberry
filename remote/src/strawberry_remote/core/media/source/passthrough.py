"""Whether a source's pictures can be sent as they are, with no re-encode."""

from strawberry_remote.core.media.encode.video import codec_family
from strawberry_remote.core.media.source.constants import (
    PASSABLE_PIXEL_FORMATS,
    REMUX_BITRATE_TOLERANCE,
)


def passes_through(
    codec: str,
    b_frames: bool,
    bitrate: int | None,
    target: str,
    budget: int,
    pixel_format: str | None,
) -> bool:
    """Whether a `codec` stream can go out as `target` unchanged: the same family,
    8-bit 4:2:0, pictures in order, and a known bitrate within `budget`."""
    return (
        codec_family(codec) == codec_family(target)
        and pixel_format in PASSABLE_PIXEL_FORMATS
        and not b_frames
        and bool(budget)
        and bool(bitrate)
        and (bitrate or 0) <= budget * REMUX_BITRATE_TOLERANCE
    )
