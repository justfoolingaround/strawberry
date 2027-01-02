"""The subtitle track being shown, switchable while a stream plays."""

from typing import final

from av import VideoFrame

from .cues import CueSource
from .overlay import composite
from .render import PillowRenderer, SubtitleRenderer


@final
class SubtitleBurner:
    """Burns the selected track's cues into frames; no cue, no change."""

    def __init__(self, renderer: SubtitleRenderer | None = None) -> None:
        self._renderer: SubtitleRenderer = renderer or PillowRenderer()
        self._cues: CueSource | None = None

    def select(self, cues: CueSource | None) -> None:
        """Show these cues from the next frame on (None: show nothing)."""
        self._cues = cues

    @property
    def showing(self) -> bool:
        return self._cues is not None

    def __call__(self, frame: VideoFrame, seconds: float | None) -> VideoFrame:
        cues = self._cues
        if cues is None or seconds is None:
            return frame
        active = cues.active_at(seconds)
        if not active:
            return frame
        return composite(
            frame, self._renderer.render(active, frame.width, frame.height)
        )
