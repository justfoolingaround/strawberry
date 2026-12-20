"""Constants of strawberry.app.queue."""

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
