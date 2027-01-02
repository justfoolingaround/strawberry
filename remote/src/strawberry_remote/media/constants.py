"""Constants of strawberry_remote.media."""

import re
from typing import Final

HIGHEST: Final = 1080
"""The tallest picture looked up when nothing says how much will be sent."""

RESOLVE_TIMEOUT_SECONDS: Final = 60.0

RESOLVE_ATTEMPTS: Final = 3
"""Look up a link, prove it opens, and if it does not, look up again: this often."""

RESOLVE_RETRY_SECONDS: Final = 3.0
"""How long to wait between those lookups."""

URL: Final = re.compile(r"https?://[^\s'\"]+")

PLAYLIST_LIMIT: Final = 200
