"""Pictures a hardware decoder leaves in uncached memory, copied out in one pass."""

import numpy as np
from av import VideoFrame

from strawberry_remote.core.media.accel.constants import UNCACHED_DECODERS


def leaves_uncached(decoder: str) -> bool:
    """Whether `decoder`'s pictures sit where the CPU reads them 5-9x slower."""
    return decoder in UNCACHED_DECODERS


def copy_out(frame: VideoFrame) -> VideoFrame:
    """`frame` in ordinary memory: one sequential read of each plane (11 ms for
    1080p on a Pi 4), where a scaler's scattered reads took 40 ms."""
    out = VideoFrame(frame.width, frame.height, frame.format.name)
    for target, plane in zip(out.planes, frame.planes, strict=True):
        into = np.frombuffer(target, np.uint8)
        read = np.frombuffer(plane, np.uint8)
        if target.line_size == plane.line_size:
            into[:] = read[: into.size]  # the decoder's extra rows (1088) stay behind
            continue
        rows, width = target.height, min(target.line_size, plane.line_size)
        source = read[: rows * plane.line_size].reshape(rows, plane.line_size)
        into.reshape(rows, target.line_size)[:, :width] = source[:, :width]
    out.pts, out.time_base = frame.pts, frame.time_base  # the source sets both
    out.color_range, out.colorspace = frame.color_range, frame.colorspace
    return out
