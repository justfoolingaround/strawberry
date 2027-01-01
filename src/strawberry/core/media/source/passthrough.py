"""Whether a source's pictures can be sent as they are, with no re-encode."""

from strawberry.core.media.encode.video import codec_family
from strawberry.core.media.source.constants import REMUX_BITRATE_TOLERANCE


def passes_through(
    codec: str, b_frames: bool, bitrate: int | None, target: str, budget: int
) -> bool:
    """Whether a `codec` stream can go out as `target` unchanged: the same family,
    pictures in presentation order, and a known bitrate near `budget`."""
    return (
        codec_family(codec) == codec_family(target)
        and not b_frames
        and bool(budget)
        and bool(bitrate)
        and (bitrate or 0) <= budget * REMUX_BITRATE_TOLERANCE
    )
