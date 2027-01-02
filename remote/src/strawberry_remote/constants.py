"""Constants of strawberry_remote."""

TRACKED_PACKAGES = (
    "strawberry",
    "av",
    "davey",
    "pynacl",
    "aiohttp",
    "pydantic",
    "loguru",
    "uvloop",
)

URL_LIMIT = 8192
"""The longest link that can be queued: a magnet with many trackers runs past 2 KB."""
