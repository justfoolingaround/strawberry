"""Fitting a picture to the stream's size without stretching it.

A persistent stream is announced at one size, and the files played on it are
not all that shape. Scaling each to the announced size would squash a 4:3 clip
into 16:9; instead it is scaled to fit and padded with black bars.
"""

from __future__ import annotations

from typing import final

import av
import av.filter
from av import VideoFrame

from strawberry_remote.core.media.accel import ScaleMode
from strawberry_remote.core.media.source.constants import FULL_RANGE, PLANAR_420


@final
class Fitter:
    """Scale to fit inside `width` x `height`, centre, pad with black; crop to
    `display` first when a hardware decoder hands out the coded size (1088 rows)."""

    def __init__(
        self,
        width: int,
        height: int,
        *,
        scale: ScaleMode = "bicubic",
        display: tuple[int, int] | None = None,
    ) -> None:
        self.width: int = width
        self.height: int = height
        self.scale: ScaleMode = scale
        self.display: tuple[int, int] | None = display
        self._graph: av.filter.Graph | None = None
        self._key: tuple[int, int, str, int] | None = None

    def exact(self, frame: VideoFrame) -> bool:
        return frame.width == self.width and frame.height == self.height

    def __call__(self, frame: VideoFrame) -> VideoFrame:
        if self.exact(frame):
            return frame.reformat(format=PLANAR_420)
        key = (frame.width, frame.height, frame.format.name, frame.color_range)
        if self._graph is None or key != self._key:
            self._graph = self._build(frame)
            self._key = key
        graph = self._graph
        graph.push(frame)
        out = graph.pull()
        assert isinstance(out, VideoFrame)
        out.pts = frame.pts
        out.time_base = frame.time_base
        return out

    def _cropped(self, template: VideoFrame) -> tuple[int, int] | None:
        """The size to crop to, when the frame carries coded-size padding."""
        display = self.display
        if display is None or display == (template.width, template.height):
            return None
        if display[0] > template.width or display[1] > template.height:
            return None
        return display

    def _build(self, template: VideoFrame) -> av.filter.Graph:
        graph = av.filter.Graph()
        source = graph.add_buffer(template=template)
        chain: list[av.filter.context.FilterContext] = []
        width, height = template.width, template.height
        crop = self._cropped(template)
        if crop is not None:
            width, height = crop
            chain.append(graph.add("crop", f"{width}:{height}:0:0"))
        plain = (
            template.format.name == PLANAR_420 and template.color_range != FULL_RANGE
        )
        fits = width <= self.width and height <= self.height
        # Padding alone is a pointer move and a fill; scaling costs 7x that on a Pi.
        if not (plain and fits and (width == self.width or height == self.height)):
            chain.append(
                graph.add(
                    "scale",
                    f"w={self.width}:h={self.height}:flags={self.scale}:"
                    + "force_original_aspect_ratio=decrease:out_range=tv",
                )
            )
        chain += [
            graph.add("pad", f"{self.width}:{self.height}:(ow-iw)/2:(oh-ih)/2:black"),
            graph.add("setsar", "1"),
            graph.add("format", f"pix_fmts={PLANAR_420}"),
        ]
        sink = graph.add("buffersink")
        previous = source
        for node in (*chain, sink):
            previous.link_to(node)
            previous = node
        graph.configure()
        return graph
