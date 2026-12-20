"""Settings for webtorrent."""

import re
from pathlib import Path
from typing import Final

MEDIA_SUFFIXES: Final = frozenset(
    {
        ".mkv",
        ".mp4",
        ".m4v",
        ".avi",
        ".mov",
        ".webm",
        ".ts",
        ".m2ts",
        ".mpg",
        ".mpeg",
        ".wmv",
        ".flv",
        ".ogv",
        ".mp3",
        ".flac",
        ".m4a",
        ".ogg",
        ".opus",
        ".wav",
        ".aac",
        ".wma",
    }
)
"""File extensions offered for playback."""

SELECT: Final = "so"
"""BEP 53 file selection parameter."""

METADATA_SECONDS: Final = 45.0
"""Seconds to wait for torrent metadata."""

INSTALL_HINT: Final = (
    "torrents need Node and the webtorrent library: `bun add -g webtorrent-cli` "
    + "(or `npm i -g webtorrent-cli`)"
)
"""Installation instructions for a missing engine."""

BRIDGE: Final = Path(__file__).parent / "engines" / "bridge.mjs"
"""Node entry point for the JSON lines protocol."""

MODULE_ENV: Final = "STRAWBERRY_WEBTORRENT_MODULE"
"""Environment override for the library path."""

STOP_WAIT_SECONDS: Final = 3.0
"""Seconds to allow for process exit."""

ANSWER_GRACE_SECONDS: Final = 5.0
"""Extra seconds for the bridge to report a timeout."""
STOP_SECONDS: Final = 1.0
"""Time budget for the stop command in seconds before protocol grace."""
MILLISECONDS: Final = 1000
"""Milliseconds in a second."""
HASH_PREFIX: Final = 8
"""Characters of the info hash used to identify a torrent in logs."""

START_FAILURE: Final = "could not start the torrent engine. Check Node and webtorrent."
"""Startup failure shared by callers waiting for the same bridge."""
SAFE_DIAGNOSTIC: Final = re.compile(r"[a-zA-Z ]+")
"""Plain stderr messages without links, addresses or query parameters."""

SUBTITLE_LIMIT: Final = 16
"""Subtitle files of one torrent file that are given an address."""

YEAR_SUFFIX = r"\s+((?:19|20)\d\d)$"
"""A release year left on the end of a parsed title."""
