"""Blend only the affected plane slices, respecting padding and 4:2:0 siting."""

from functools import lru_cache

import av
import numpy as np
from numpy.typing import NDArray

import strawberry_remote.core.media.subtitles.constants as c

from .render import RenderedSubtitle

type _Words = NDArray[np.uint16]
type _Blend = tuple[int, int, _Words, _Words]


def _blend(x: int, y: int, alpha: _Words, color: _Words) -> _Blend:
    return x, y, c.MAX_CHANNEL - alpha, color * alpha + c.MAX_CHANNEL // 2


@lru_cache(maxsize=c.BLEND_CACHE)
def _prepare(
    sub: RenderedSubtitle, fmt: str, full: bool, hd: bool
) -> tuple[_Blend, ...]:
    x, y = sub.x, sub.y
    pixels = np.frombuffer(sub.rgba, np.uint8).reshape(
        sub.height, sub.width, c.RGBA_CHANNELS
    )
    alpha = pixels[:, :, c.RGB_CHANNELS].astype(np.uint16)
    if fmt == "rgb24":
        return (
            _blend(
                x,
                y,
                alpha[:, :, None],
                pixels[:, :, : c.RGB_CHANNELS].astype(np.uint16),
            ),
        )
    r = pixels[:, :, 0].astype(np.float64)
    g = pixels[:, :, 1].astype(np.float64)
    b = pixels[:, :, 2].astype(np.float64)
    kr, kb = c.BT709 if hd else c.BT601
    luma = kr * r + (1 - kr - kb) * g + kb * b
    values = luma if full else c.BLACK + luma * (c.LUMA_SPAN / c.MAX_CHANNEL)
    planes = [_blend(x, y, alpha, values.round().astype(np.uint16))]
    # Chroma samples cover 2x2 luma pixels. Average premultiplied colors
    # so transparent neighbors contribute only the original frame color.
    padding = (
        (y % c.BLOCK, (y + sub.height) % c.BLOCK),
        (x % c.BLOCK, (x + sub.width) % c.BLOCK),
    )

    def average(channel: NDArray[np.float64]) -> NDArray[np.float64]:
        padded = np.pad(channel, padding)
        h, w = _dimensions(padded)
        return padded.reshape(h // c.BLOCK, c.BLOCK, w // c.BLOCK, c.BLOCK).mean(
            axis=(1, -1)
        )

    opacity = alpha.astype(np.float64)
    coverage = average(opacity)
    for delta, k in ((b - luma, kb), (r - luma, kr)):
        chroma = c.NEUTRAL + delta * (
            (1 if full else c.CHROMA_SPAN / c.MAX_CHANNEL) / (2 * (1 - k))
        )
        color = average(chroma * opacity) / np.maximum(coverage, 1 / c.BLOCK**2)
        planes.append(
            _blend(
                x // c.BLOCK,
                y // c.BLOCK,
                coverage.round().astype(np.uint16),
                color.clip(0, c.MAX_CHANNEL).round().astype(np.uint16),
            )
        )
    return tuple(planes)


def _dimensions(
    array: np.ndarray[tuple[int, ...], np.dtype[np.uint16 | np.float64]],
) -> tuple[int, int]:
    return array.shape[0], array.shape[1]


def _copy_frame(frame: av.VideoFrame) -> av.VideoFrame:
    copy = av.VideoFrame(frame.width, frame.height, frame.format.name)
    for source, target in zip(frame.planes, copy.planes, strict=True):
        if source.line_size == target.line_size:
            memoryview(target)[:] = memoryview(source)
            continue
        # Decoder strides can exceed the alignment of freshly allocated frames.
        stride = source.line_size
        width = min(stride, target.line_size)
        rows = np.frombuffer(source, np.uint8).reshape(source.height, stride)
        dest = np.frombuffer(target, np.uint8).reshape(target.height, target.line_size)
        dest[:, :width] = rows[:, :width]
        dest[:, width:] = 0
    copy.pts = frame.pts
    copy.dts = frame.dts
    copy.duration = frame.duration
    if frame.time_base:
        copy.time_base = frame.time_base
    copy.colorspace = frame.colorspace
    copy.color_range = frame.color_range
    copy.color_trc = frame.color_trc
    copy.color_primaries = frame.color_primaries
    copy.chroma_location = frame.chroma_location
    copy.pict_type = frame.pict_type
    return copy


def composite(frame: av.VideoFrame, rendered: RenderedSubtitle | None) -> av.VideoFrame:
    """Copy pixels, timing and color for burn-in, omitting decoder side data.
    Return the original frame when no cue is visible.
    """
    if rendered is None:
        return frame
    _validate(frame, rendered)
    return _burn(_copy_frame(frame), rendered)


def composite_in_place(
    frame: av.VideoFrame, rendered: RenderedSubtitle | None
) -> av.VideoFrame:
    """Burn into an exclusively owned frame before sharing it."""
    if rendered is None:
        return frame
    _validate(frame, rendered)
    frame.make_writable()
    return _burn(frame, rendered)


def _validate(frame: av.VideoFrame, rendered: RenderedSubtitle) -> None:
    fmt = frame.format.name
    if fmt not in c.PIXEL_FORMATS:
        raise ValueError(f"Unsupported subtitle frame format: {fmt}")
    if (
        min(rendered.x, rendered.y) < 0
        or rendered.x + rendered.width > frame.width
        or rendered.y + rendered.height > frame.height
    ):
        raise ValueError("Subtitle rectangle lies outside the frame")


def _burn(frame: av.VideoFrame, rendered: RenderedSubtitle) -> av.VideoFrame:
    fmt = frame.format.name
    blends = _prepare(
        rendered,
        fmt,
        fmt == "yuvj420p" or frame.color_range == c.FULL_RANGE,
        frame.colorspace == c.HD_MATRIX,
    )
    for plane, (x, y, inverse, foreground) in zip(frame.planes, blends, strict=True):
        rows = np.frombuffer(plane, np.uint8).reshape(plane.height, plane.line_size)
        if fmt == "rgb24":
            rows = rows[:, : frame.width * c.RGB_CHANNELS].reshape(
                frame.height, frame.width, c.RGB_CHANNELS
            )
        h, w = _dimensions(foreground)
        rect = rows[y : y + h, x : x + w]
        rect[:] = (rect * inverse + foreground) // c.MAX_CHANNEL
    return frame
