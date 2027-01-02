"""Settings for extension discovery and validation."""

import enum
import re
from collections.abc import Mapping
from typing import Final


class Capability(enum.IntFlag):
    """Source capabilities in wire order, one bit per operation."""

    NONE = 0
    METADATA = enum.auto()
    """`metadata`: the full facts about a link; may take a while."""
    STREAMS = enum.auto()
    """`streams`: direct addresses to play."""
    LISTING = enum.auto()
    """`multiple` and `listing`: links that name several things."""
    SEARCH = enum.auto()
    """`search`: needs a `hint` in the manifest."""
    PEEK = enum.auto()
    """Quick title and duration lookup."""
    YTDLP = enum.auto()
    """`ytdlp_url`: some of its links yt-dlp can play too."""
    NEXT = enum.auto()
    """Next item for autoplay."""


ID_PATTERN: Final = re.compile(r"[a-z0-9][a-z0-9_-]*")
"""Allowed extension identifiers."""

SETTINGS_ENTRY: Final = re.compile(r"[A-Za-z_][\w.]*:[A-Za-z_]\w*")
"""How a manifest names its settings class: `module:Class`."""

ICON_PATH_CHARACTERS: Final = re.compile(r"[MmLlHhVvCcSsQqTtAaZz0-9eE+\-., \n]*")
"""Allowed SVG path characters."""

ICON_VIEWBOX: Final = re.compile(
    r"-?\d+(?:\.\d+)? -?\d+(?:\.\d+)? \d+(?:\.\d+)? \d+(?:\.\d+)?"
)
"""Four numeric SVG viewbox coordinates."""

MAX_ICON_PATH: Final = 8192
"""Maximum SVG path length in characters."""

CAPABILITY_NAMES: Final = {c.name.lower(): c for c in Capability if c.name and c.value}
"""Manifest names for the capability bits."""

NAMESPACE: Final = "strawberry_remote.ext"

PROXY_ID: Final = "stream-proxy"
"""The dependency extension every source's streams pass through."""
"""Package searched for extensions."""

ENTRY_POINT_GROUP: Final = NAMESPACE
"""Entry point group for external extensions."""

PACKAGE_MANIFEST: Final = "manifest.toml"
"""Manifest filename for package extensions."""

RESERVED: Final = frozenset({"api", "registry", "constants", "settings"})
"""Modules that belong to the registry."""

CAPABILITY_METHODS: Final[Mapping[Capability, tuple[str, ...]]] = {
    Capability.PEEK: ("peek",),
    Capability.METADATA: ("metadata",),
    Capability.STREAMS: ("streams",),
    Capability.YTDLP: ("ytdlp_url",),
    Capability.LISTING: ("multiple", "listing"),
    Capability.SEARCH: ("search",),
    Capability.NEXT: ("following",),
}
"""Overrides required for each capability."""
DEFAULT_RANK: Final = 100
"""Claim priority when no rank is specified."""
DEFAULT_VIEWBOX: Final = "0 0 24 24"
"""Default SVG icon coordinates."""
