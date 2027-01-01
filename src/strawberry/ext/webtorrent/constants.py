"""Settings for webtorrent."""

import re
from pathlib import Path
from typing import Final

from strawberry.common.constants import (
    IPV4_MAPPED_PATTERN,
    IPV4_PATTERN,
    IPV6_PATTERN,
)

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
START_SECONDS: Final = 20.0
"""Seconds Node has to load the library and announce the bridge (slow on a Pi)."""
RELEASE_SECONDS: Final = 5.0
"""Time budget for releasing a torrent in seconds before protocol grace."""
PROTOCOL_LINE_BYTES: Final = 16 * 1024 * 1024
"""Longest bridge line read; the bridge answers "too large" instead of writing more."""
PIPE_CHUNK_BYTES: Final = 64 * 1024
"""Bytes read at a time when emptying a stopped bridge's pipes."""
STOP_SECONDS: Final = 1.0
"""Time budget for the stop command in seconds before protocol grace."""
MILLISECONDS: Final = 1000
"""Milliseconds in a second."""
HASH_PREFIX: Final = 8
"""Characters of the info hash used to identify a torrent in logs."""

START_FAILURE: Final = "could not start the torrent engine"
"""How every startup failure begins; the reason follows."""
NO_NODE: Final = "Node could not be run"
"""Startup failure: the Node executable did not launch."""
START_TIMEOUT: Final = "it did not start within {seconds:.0f} seconds"
"""Startup failure: Node launched but the bridge never announced itself."""
START_EXIT: Final = "it stopped while starting (check the webtorrent library)"
"""Startup failure: the bridge exited before announcing itself."""
NOT_ANSWERING: Final = "the torrent engine stopped responding; it will be restarted"
"""A request the bridge never answered, unlike one it answered with a timeout."""
ENGINE_STOPPED: Final = "the torrent engine stopped"
"""The bridge exited or its pipe broke while a request waited."""
SAFE_DIAGNOSTIC: Final = re.compile(r"[a-zA-Z ]+")
"""Plain stderr messages without links, addresses or query parameters."""

SUBTITLE_LIMIT: Final = 16
"""Subtitle files of one torrent file that are given an address."""

KEEP_STREAMED: Final = 2
"""Torrents held for playback at once: the one playing and the one opened ahead."""

SELECTION_LIMIT: Final = 10_000
"""Most file numbers one `so=` selection may name; the rest are ignored."""

HIDDEN_LINK: Final = "[link]"
"""What a link, tracker address or query in an error message is replaced by."""
HIDDEN_ADDRESS: Final = "[address]"
"""What a network address in an error message is replaced by."""
HIDDEN_HASH: Final = "[torrent]"
"""What an info hash in an error message is replaced by."""
LINK_TEXT: Final = re.compile(
    r"magnet:\S*|[A-Za-z][A-Za-z0-9+.-]*://\S*|\S*[?&][^\s=]+=\S*"
)
"""Links, tracker URLs and query strings inside third-party error text."""
ADDRESS_TEXT: Final = re.compile(
    rf"{IPV4_MAPPED_PATTERN}|{IPV4_PATTERN}|{IPV6_PATTERN}"
    + r"|\b[\w-]+(?:\.[\w-]+)+:\d+\b"
)
"""IP addresses and host:port pairs inside third-party error text."""
HASH_TEXT: Final = re.compile(r"\b[0-9a-fA-F]{40}\b|\b[A-Za-z2-7]{32}\b")
"""Hex and base32 info hashes inside third-party error text."""

YEAR_SUFFIX = r"\s+((?:19|20)\d\d)$"
"""A release year left on the end of a parsed title."""
