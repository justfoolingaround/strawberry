"""Where Twitch's web interface is, and the persisted queries Strawberry sends it."""

import re
from collections.abc import Mapping
from typing import Final

from strawberry_remote.common.models import Frozen

BASE_URL: Final = "https://gql.twitch.tv"
CLIENT_ID: Final = "kimne78kx3ncx6brgo4mv6wki5h1ko"
"""The public web client's id (streamlink's `TwitchAPI.CLIENT_ID`)."""

SITE: Final = "https://www.twitch.tv"
HOSTS: Final = ("twitch.tv", "www.twitch.tv", "m.twitch.tv")
RESERVED: Final = ("directory", "videos", "search")
"""First path segments that are pages of Twitch itself, not channels."""
LOGIN: Final = re.compile(r"[a-zA-Z0-9_]+")
SLUG: Final = re.compile(r"[\w-]+")

REQUEST_TIMEOUT_SECONDS: Final = 10.0
PEEK_SECONDS: Final = 1.0
"""How long adding a link may wait for Twitch to name it."""

REFUSED_STATUSES: Final = (401, 403)
VIDEOS_PAGE: Final = 30
DIRECTORY_PAGE: Final = 30
CLIPS_PAGE: Final = 20
"""yt-dlp's `TwitchVideosClipsIE._PAGE_LIMIT`: other sizes make Twitch skip clips."""

PAGE_SIZES: Final[Mapping[str, int]] = {
    "videos": VIDEOS_PAGE,
    "clips": CLIPS_PAGE,
    "category": DIRECTORY_PAGE,
}
LOG_EXCERPT: Final = 200
"""How much of an error Twitch reported is written to the log."""

DEFAULT_PERIOD: Final = "7d"
CLIP_PERIODS: Final[Mapping[str, str]] = {
    "24hr": "LAST_DAY",
    "7d": "LAST_WEEK",
    "30d": "LAST_MONTH",
    "all": "ALL_TIME",
}
"""The `range=` of a clips page address, and the `criteria.filter` it stands for
(yt-dlp's `TwitchVideosClipsIE._RANGE`)."""

DIRECTORY_IMAGE_WIDTH: Final = 50
RECOMMENDATIONS_PLATFORM: Final = "web"

CHECK: Final = "Twitch asked for a browser check, so this cannot be listed from here"
STALE: Final = (
    "Twitch changed its web interface, so this cannot be read until Strawberry"
    + " is updated"
)
UNREACHABLE: Final = "Could not reach Twitch"
OFFLINE: Final = "Twitch has no live stream for this channel right now"
UNEXPECTED: Final = "Twitch returned an unexpected answer"
INCOMPLETE: Final = "Twitch returned an incomplete answer"
FAILED: Final = "Twitch could not answer this request"
INTEGRITY_WORDS: Final = (
    "integrity",
    "auth",
    "forbidden",
    "access denied",
    "permission",
)
STALE_WORD: Final = "persistedquerynotfound"

YT_DLP: Final = "yt-dlp 2026.12.18, yt_dlp/extractor/twitch.py"
STREAMLINK: Final = "streamlink 8.6.3, plugins/twitch.py"
RECORDED: Final = "recorded from twitch.tv's own web client; in neither project"


class Digest(Frozen):
    """A persisted query's sha256 and which project (or recording) it came from."""

    value: str
    origin: str


def _digest(value: str, origin: str) -> Digest:
    return Digest(value=value, origin=origin)


DIGESTS: Final[Mapping[str, Digest]] = {
    "ChannelShell": _digest(
        "fea4573a7bf2644f5b3f2cbbdcbee0d17312e48d2e55f080589d053aad353f11", STREAMLINK
    ),
    "PlaybackAccessToken": _digest(
        "ed230aa1e33e07eebb8928504583da78a5173989fadfb1ac94be06a04f3cdbe9", STREAMLINK
    ),
    "StreamMetadata": _digest(
        "ad022ca32220d5523d03a23cbcb5beaa1e0999889c1f8f78f9f2520dafb5cae6", YT_DLP
    ),
    "VideoMetadata": _digest(
        "45111672eea2e507f8ba44d101a61862f9c56b11dee09a15634cb75cb9b9084d",
        YT_DLP + "; streamlink agrees",
    ),
    "FilterableVideoTower_Videos": _digest(
        "67004f7881e65c297936f32c75246470629557a393788fb5a69d6d9a25a8fd5f", YT_DLP
    ),
    "ClipsCards__User": _digest(
        "1cd671bfa12cec480499c087319f26d21925e9695d1f80225aae6a4354f23088", YT_DLP
    ),
    "ClipFeedLandedClip": _digest(
        "0e17c87f9c984632082f03a75c67b40dffc3c4a604913b286692b6ceafe845f7", RECORDED
    ),
    "DirectoryPage_Game": _digest(
        "86bcceb4e8b1a51256ff8eed8bd8aae4acacf80d737efe904f84f3aeadf8cafd", RECORDED
    ),
    "SearchTray_SearchSuggestions": _digest(
        "1d2cd6ae289d7baa682ef4437ab010c8ea42749ebb81c052f87a8a857ea93378", RECORDED
    ),
    "SearchResultsPage_SearchResults": _digest(
        "ee645fed322a59291288b848838f8c307451462ae10e78c66e8e8a11297447f4", RECORDED
    ),
    "ChannelRoot_AboutPanel": _digest(
        "3b9cd4edd28e8e6f7ba6152a56157bc2b1c1a8f6e81d70808ad1b85250e5288f", RECORDED
    ),
    "ChannelPanels": _digest(
        "06d5b518ba3b016ebe62000151c9a81f162f2a1430eb1cf9ad0678ba56d0a768", RECORDED
    ),
    "StreamSchedule": _digest(
        "566e760a2eef3bab1a7f38780fa6d706eb2c16655190b63bb5cd64a0507a7603", RECORDED
    ),
}
HASHES: Final[Mapping[str, str]] = {n: d.value for n, d in DIGESTS.items()}

AD_TITLE: Final = "Amazon"
"""A segment titled with this is an ad."""

AD_CLASS: Final = "twitch-stitched-ad"
"""A date range of this class covers an ad break."""

AD_ID_PREFIX: Final = "stitched-ad-"
"""The id of an ad break's date range starts with this."""

USHER_URL: Final = "https://usher.ttvnw.net/api/v2/channel/hls/{login}.m3u8"
"""A channel's live playlist (streamlink's `UsherService`)."""

PLAYER_ORIGIN: Final = "https://player.twitch.tv"
"""Referer and origin the embedded player sends; streamlink sends them too."""

PLAYER_TYPE: Final = "embed"
"""The player the access token is asked for: the embedded one (streamlink's default)."""

TOKEN_PLATFORM: Final = "site"
"""The `platform` of the access token request."""

USHER_QUERY: Final[Mapping[str, str]] = {
    "platform": "web",
    "allow_source": "true",
    "allow_audio_only": "true",
    "playlist_include_framerate": "true",
    "multigroup_video": "true",
    "supported_codecs": "h264",
    "fast_bread": "True",
}
"""The fixed parts of the usher query; the random `p`, `sig` and `token` are added."""

RANDOM_RANGE: Final = 999_999
"""`p` is a random number below this."""

PREFETCH_TAG: Final = "#EXT-X-TWITCH-PREFETCH:"
"""Announces a segment that is still being made, which a player may already ask for."""

LOW_RATE_LIMIT = 30
"""The highest frame rate of ordinary variants; above it is the 60 fps class."""
