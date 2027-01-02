"""The subtitles of whatever is playing: what is on offer, what is shown, and why."""

from strawberry_remote.subtitles.current import CurrentSubtitles
from strawberry_remote.subtitles.session import SubtitleSession, SubtitleUnavailable

__all__ = ["CurrentSubtitles", "SubtitleSession", "SubtitleUnavailable"]
