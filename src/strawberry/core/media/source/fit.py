"""Fitting a picture to the stream's size without stretching it.

A persistent stream is announced at one size, and the files played on it are
not all that shape. Scaling each to the announced size would squash a 4:3 clip
into 16:9; instead it is scaled to fit and padded with black bars.
"""

from __future__ import annotations

import av
import av.filter
from av.video.frame import VideoFrame


class Fitter:
    """Scale to fit inside `width` x `height`, centre, pad with black."""

    def __init__(self, width: int, height: int) -> None:
        self.width: int = width
        self.height: int = height
        self._graph: av.filter.Graph | None = None
        self._key: tuple[int, int, str] | None = None

    def exact(self, frame: VideoFrame) -> bool:
        return frame.width == self.width and frame.height == self.height

    def __call__(self, frame: VideoFrame) -> VideoFrame:
        if self.exact(frame):
            return frame.reformat(format="yuv420p")
        key = (frame.width, frame.height, frame.format.name)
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

    def _build(self, template: VideoFrame) -> av.filter.Graph:
        graph = av.filter.Graph()
        source = graph.add_buffer(template=template)
        chain = [
            graph.add(
                "scale",
                f"w={self.width}:h={self.height}:"
                + "force_original_aspect_ratio=decrease:out_range=tv",
            ),
            graph.add("pad", f"{self.width}:{self.height}:(ow-iw)/2:(oh-ih)/2:black"),
            graph.add("setsar", "1"),
            graph.add("format", "pix_fmts=yuv420p"),
        ]
        sink = graph.add("buffersink")
        previous = source
        for node in (*chain, sink):
            previous.link_to(node)
            previous = node
        graph.configure()
        return graph
