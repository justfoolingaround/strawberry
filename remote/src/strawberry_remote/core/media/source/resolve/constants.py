"""Constants of strawberry_remote.core.media.source.resolve."""

import re

HIGHEST = 1080

RESOLVE_TIMEOUT_SECONDS = 60

URL = re.compile(r"https?://[^\s'\"]+")

PLAYLIST_LIMIT = 200
