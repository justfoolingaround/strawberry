"""Settings for yt_dlp."""

from strawberry_remote.media.constants import HIGHEST

PREFERRED_THUMBNAIL_WIDTH = 300
"""Minimum thumbnail width in pixels for a list row."""

LIVE_STATES = frozenset({"is_live", "is_upcoming"})
"""Statuses for live and scheduled broadcasts."""

FINISHED_VIDEO_ARGS = {"youtube": {"skip": ["hls"]}}
"""For a YouTube video known not to be live: its HLS manifests (two requests,
about 0.6 s) are not fetched, as only its plain files are played."""


def _rate_class(fps: int) -> str:
    """60 fps renditions and the rest: sites offer each size in one or the other."""
    return (
        f"[fps>{LOW_RATE_LIMIT}]"
        if fps > LOW_RATE_LIMIT
        else f"[fps<={LOW_RATE_LIMIT}]"
    )


def _preferred(
    max_height: int, points: tuple[tuple[int, int], ...], codecs: tuple[str, ...]
) -> str:
    """Selectors for what the device keeps up with, its codecs first, best first;
    each (height, fps) point matches the one rate class it can play."""
    chosen: list[str] = []
    for height, fps in points:
        limit = f"[height<={min(height, max_height)}]{_rate_class(fps)}"
        for codec in (*codecs, ""):
            wanted = f"[vcodec^={codec}]" if codec else ""
            chosen.append(
                f"bestvideo{limit}{wanted}[protocol^=http][format_note!*=Premium]"
                + "+bestaudio[protocol^=http]"
            )
    return "".join(f"{s}/" for s in chosen)


def format_for(
    max_height: int = HIGHEST,
    points: tuple[tuple[int, int], ...] = (),
    codecs: tuple[str, ...] = (),
) -> str:
    """The yt-dlp format selector for the best picture up to `max_height`,
    taking what the device plays best first when `points` says what that is."""
    h = f"[height<={max_height}]"
    return _preferred(max_height, points, codecs) + (
        f"bestvideo{h}[protocol^=http][format_note!*=Premium]"
        "+bestaudio[protocol^=http]"
        f"/best{h}[protocol^=http][format_note!*=Premium]"
        f"/bestvideo{h}+bestaudio"
        f"/best{h}"
    )


LOW_RATE_LIMIT = 30
"""The highest rate of a site's ordinary renditions; above it is the 60 fps class."""

FORMAT = format_for(HIGHEST)
"""Default selection at the maximum supported height."""
SUBTITLE_FORMATS = ("srv3", "ass", "ssa", "vtt", "srt")
"""The captions read, best first: YouTube's own keep their colours and places."""

ORIGINAL = "-orig"
"""How yt-dlp marks the language a video's speech was recognised in."""

TIMED_TEXT = "/api/timedtext"
"""Where YouTube serves captions."""

RECOGNISED = "asr"
"""The `kind` of a YouTube caption address that gives recognised speech."""

TRANSLATED = "tlang"
"""The query field of a caption address that asks for a machine translation."""

WATCH_URL = "https://www.youtube.com/watch?v={}"
"""Fallback page for flat entries with only a YouTube id."""
