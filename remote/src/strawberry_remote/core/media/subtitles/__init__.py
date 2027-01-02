"""Select, decode and burn text subtitles at playback positions in seconds."""

from .burner import SubtitleBurner
from .cues import Cue, CueIndex, Run, parse
from .embedded import embedded_tracks, read_embedded
from .live import LiveCues
from .overlay import composite, composite_in_place
from .render import PillowRenderer, RenderedSubtitle, SubtitleRenderer
from .tracks import (
    SubtitleTrack,
    choose,
    is_forced,
    language_of,
    match_sidecars,
    track_label,
)

__all__ = [
    "Cue",
    "CueIndex",
    "LiveCues",
    "PillowRenderer",
    "RenderedSubtitle",
    "Run",
    "SubtitleBurner",
    "SubtitleRenderer",
    "SubtitleTrack",
    "choose",
    "composite",
    "composite_in_place",
    "embedded_tracks",
    "is_forced",
    "language_of",
    "match_sidecars",
    "parse",
    "read_embedded",
    "track_label",
]
