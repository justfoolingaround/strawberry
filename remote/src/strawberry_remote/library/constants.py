"""Constants of strawberry_remote.library."""

MEDIA_SUFFIXES = frozenset(
    {
        ".mp4", ".m4v", ".mkv", ".webm", ".mov", ".avi", ".ts", ".m2ts", ".flv",
        ".wmv", ".mpg", ".mpeg", ".ogv", ".mp3", ".m4a", ".aac", ".flac",
        ".wav", ".ogg", ".oga", ".opus",
    }
)  # fmt: skip

WIDTH = 480

QUALITY = 80

OPEN_TIMEOUT = 10.0
