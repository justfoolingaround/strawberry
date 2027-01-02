"""Settings for the subtitles of the item being played."""

from typing import Final

AUTO: Final = "auto"
"""The mode in which the track is picked from the preferred languages."""

OFF: Final = "off"
"""The mode in which no subtitles are shown."""

FETCH_TIMEOUT_SECONDS: Final = 10.0
"""Seconds allowed to download one subtitle file."""

MAX_FILE_BYTES: Final = 5_000_000
"""Subtitle files larger than this are not read (real ones are tens of kilobytes)."""

READY_WAIT_SECONDS: Final = 2.0
"""How long playback waits for the chosen track's cues before starting without them."""

DEFAULT_LANGUAGES: Final = ("en",)
"""The languages picked automatically, best first."""
