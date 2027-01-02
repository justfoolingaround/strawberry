"""Constants of strawberry_remote.queue."""

TITLE_LOOKUP_SECONDS = 30.0

QUICK_NAME_SECONDS = 1.5
"""How long adding a link may wait for its name from YouTube's quick route."""

QUICK_PLAYLIST_SECONDS = 8.0

QUICK_REQUEST_SECONDS = 6.0

DIRECT_SUFFIXES = (
    ".mp4", ".m4v", ".mkv", ".webm", ".mov", ".ts", ".m3u8", ".mpd", ".mp3",
    ".m4a", ".aac", ".flac", ".wav", ".ogg", ".opus", ".flv",
)  # fmt: skip

NETWORK_SCHEMES = ("http", "https")

AUTOPLAY_LOOKUP_SECONDS = 60.0
"""How long to wait for a source to name what follows (a torrent's file list can
take most of a minute); the queue is not waiting, the current item is playing."""

AUTOPLAY_REMEMBERED = 50
"""How many autoplayed links are remembered, so two videos that each offer the
other do not play forever."""
