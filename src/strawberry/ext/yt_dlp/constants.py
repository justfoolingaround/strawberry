"""Settings for yt_dlp."""

from strawberry.core.media.source.resolve.constants import HIGHEST

PREFERRED_THUMBNAIL_WIDTH = 300
"""Minimum thumbnail width in pixels for a list row."""

LIVE_STATES = frozenset({"is_live", "is_upcoming"})
"""Statuses for live and scheduled broadcasts."""

FINISHED_VIDEO_ARGS = {"youtube": {"skip": ["hls"]}}
"""For a YouTube video known not to be live: its HLS manifests (two requests,
about 0.6 s) are not fetched, as only its plain files are played."""


def format_for(max_height: int = HIGHEST) -> str:
    """The yt-dlp format selector for the best picture up to `max_height`."""
    h = f"[height<={max_height}]"
    return (
        f"bestvideo{h}[protocol^=http][format_note!*=Premium]"
        "+bestaudio[protocol^=http]"
        f"/best{h}[protocol^=http][format_note!*=Premium]"
        f"/bestvideo{h}+bestaudio"
        f"/best{h}"
    )


FORMAT = format_for(HIGHEST)
"""Default selection at the maximum supported height."""
WATCH_URL = "https://www.youtube.com/watch?v={}"
"""Fallback page for flat entries with only a YouTube id."""
