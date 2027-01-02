"""Settings for youtube."""

from typing import Final

BASE_URL: Final = "https://www.youtube.com"
"""Origin of YouTube pages and API calls."""

API_KEY: Final = "AIzaSyAO_FJ2SlqU8Q4STEHLGCilw_Y9_11qcW8"
"""Public key used by the web player."""

SECONDS_PER_MINUTE: Final = 60
"""Radix for each field of a duration."""

USER_AGENT: Final = "Mozilla/5.0"
"""Browser identity for JSON requests."""

VIDEO_HOSTS: Final = frozenset(
    {"youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com"}
)
"""Domains that serve video pages."""

SHORT_HOST: Final = "youtu.be"
"""Domain for abbreviated links."""

VIDEO_PATH_PREFIXES: Final = ("/shorts/", "/live/", "/embed/", "/v/")
"""Paths carrying a video identifier."""

PLAYLIST_ID_PREFIXES: Final = ("PL", "UU", "OLAK5uy")
"""Playlist families supported by browse."""

WEB_CLIENT: Final = {
    "clientName": "WEB",
    "clientVersion": "2.20260101.00.00",
    "hl": "en",
}
"""Web client used for playlists and recommendations."""

PLAYER_CLIENTS: Final = (
    {
        "clientName": "IOS",
        "clientVersion": "20.10.4",
        "deviceModel": "iPhone16,2",
        "hl": "en",
    },
    {
        "clientName": "ANDROID",
        "clientVersion": "20.10.38",
        "androidSdkVersion": 30,
        "hl": "en",
    },
    WEB_CLIENT,
)
"""Player identities in fallback order."""

VIDEO_ID_LENGTH: Final = 11
"""Characters in a video identifier."""

WATCH_URL: Final = "https://www.youtube.com/watch?v={}"
"""Canonical page for a video identifier."""

SEARCH_KEY: Final = "ytsearch"
"""Search prefix understood by yt-dlp."""

QUICK_REQUEST_SECONDS: Final = 10
"""Timeout for a quick request in seconds."""
FACTS_KEEP_SECONDS: Final = 300.0
"""How long a video's details are kept: from being queued to being played."""
FACTS_KEPT: Final = 256
"""How many videos' details are kept at most."""
THUMBNAIL: Final = "https://i.ytimg.com/vi/{}/hqdefault.jpg"
"""Preview image for a video identifier."""

SKIP_FLAGS: Final = ("isLive", "isLiveContent", "isShort", "isShorts")
"""Boolean markers for unsuitable up-next videos."""
SKIP_ENDPOINTS: Final = ("reelWatchEndpoint", "shortsLockupViewModel")
"""InnerTube structures specific to Shorts."""
SKIP_STYLES: Final = (
    "LIVE",
    "BADGE_STYLE_TYPE_LIVE_NOW",
    "WEB_PAGE_TYPE_SHORTS",
    "SHORTS",
)
"""Badges and page types that identify live streams and Shorts."""
SKIP_PATHS: Final = ("/shorts/", "/live/")
"""YouTube paths excluded from autoplay."""
