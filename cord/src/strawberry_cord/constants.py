"""Magic values of Cord: the protocol's names, and how patient to be."""

from pathlib import Path
from typing import Final, Literal

PROTOCOL_VERSION: Final = "2"

HOST: Final = "127.0.0.1"
DEFAULT_PORT: Final = 2339
API_PREFIX: Final = "/v2"

BINARY_NAME: Final = "straw-player"
BINARY_ENV: Final = "STRAW_PLAYER"
TOKEN_ENV: Final = "STRAW_DISCORD_TOKEN"
TOKEN_ENVS: Final = (TOKEN_ENV, "STRAWBERRY_TOKEN")
"""Where a user's token may be (the web UI has its own): kept from the player."""
SURVEY_ENV: Final = "STRAW_SURVEY"
PLAYER_TOKEN_ENV: Final = "STRAW_TOKEN"
"""The player's token for whoever starts it (not Discord's)."""
PLAYER_TOKEN_BYTES: Final = 32
EVERY_FOLDER: Final = Path("/")

AUTHORIZATION: Final = "Authorization"
REPLACED_CLOSE_CODE: Final = 4000
"""Another connection with our token took ours over."""

SESSION_ID_BYTES: Final = 16
HOLD_SECONDS: Final = 60
"""How long the player plays on without us."""
UNREACHABLE_SECONDS: Final = 120.0
"""After so long without the player, what it played is given up."""
RECOVERY_BACKOFF: Final = (1.0, 2.0, 5.0, 10.0)
"""Waits between attempts to play on after the player lost a session."""
PLAY_RETRY_SECONDS: Final = 1.0
REQUEST_TIMEOUT_SECONDS: Final = 15.0
MEDIA_TIMEOUT_SECONDS: Final = 60.0
"""For reading media (the player gives up at 20 s, and may have others to do first)."""
STILL_WIDTH: Final = 640

SOFTWARE: Final = "software"
"""The survey's name for FFmpeg's own decoder, and for libx264."""
SURVEY_STOP_SECONDS: Final = 100.0
"""A probe may take 90 s before the survey kills it."""
SURVEY_LINE_BYTES: Final = 4 * 1024 * 1024
"""The longest line a survey prints: its last one holds every result."""
READY_WAIT_SECONDS: Final = 20.0
RECONNECT_BACKOFF: Final = (0.5, 1.0, 2.0, 5.0, 10.0)

INFO_WAIT_SECONDS: Final = 15.0
INFO_POLL_SECONDS: Final = 0.1
RESTART_BACKOFF: Final = (0.5, 1.0, 2.0, 5.0, 15.0, 30.0)
STABLE_RUN_SECONDS: Final = 60.0
STOP_GRACE_SECONDS: Final = 5.0

PREVIEW_POLL_SECONDS: Final = 0.5
SLATE_REFRESH_SECONDS: Final = 1.0
SLATE_SUFFIX: Final = ".png"
TEMP_PREFIX: Final = "cord-"

HTTP_SCHEMES: Final = ("http", "https")
DEFAULT_CODEC: Final = "H264"
AUTO_CODEC: Final = "auto"
CODECS: Final = ("H264", "H265", "VP8", "VP9", "AV1")

# -- Discord's main gateway ----------------------------------------------------

DISCORD_API: Final = "https://discord.com/api/v9"
GATEWAY_VERSION: Final = 9
TOKEN_REFUSED_CLOSE_CODE: Final = 4004
FATAL_CLOSE_CODES: Final = frozenset({4004, 4010, 4011, 4012, 4013, 4014})
SESSION_ENDED_CLOSE_CODES: Final = frozenset({4007, 4009})
RECONNECT_DELAY: Final = 1.0
RECONNECT_DELAY_MAX: Final = 30.0
SEND_WAIT_SECONDS: Final = 30.0
JOIN_WAIT_SECONDS: Final = 20.0
STREAM_CREATE_WAIT_SECONDS: Final = 8.0
STREAM_CREATE_ATTEMPTS: Final = 2
STREAM_DELETE_WAIT_SECONDS: Final = 3.0
INVALID_SESSION_DELAY: Final = (1.0, 5.0)
RESPONSE_POLL_SECONDS: Final = 0.25
RECONNECT_CLOSE_CODE: Final = 4000
SOCKET_CLOSE_TIMEOUT_SECONDS: Final = 5
BOT_TOKEN_PREFIX: Final = "Bot "
VOICE_CAPABILITIES: Final = 1 << 7
PREVIEW_MIME: Final = "image/png"
CDN: Final = "https://cdn.discordapp.com"
ICON_SIZE: Final = 64
DM_TYPE: Final = 1
GROUP_DM_TYPE: Final = 3
STAGE_CHANNEL_TYPE: Final = 13
VOICE_CHANNEL_TYPES: Final = frozenset({2, 13})
MAX_DIRECT_CHANNELS: Final = 60
CLOSE_CODE_MEANINGS: Final[dict[int, str]] = {
    4004: "Discord rejected the token; check that it is a current user token",
    4010: "Discord refused the connection as an invalid shard",
    4011: "Discord requires sharding for this account",
    4012: "Discord does not support this gateway version",
    4013: "Discord rejected the requested intents",
    4014: "Discord rejected intents this account may not use",
}
CAMERA_KEY: Final = ""
"""A camera rides on the voice connection: it has no stream key or RTC server."""

# -- logging -------------------------------------------------------------------

type LevelName = Literal["TRACE", "DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]

NO_COMPONENT: Final = "-"
CONSOLE_FORMAT: Final = (
    "<green>{time:HH:mm:ss.SSS}</green> "
    "<level>{level: <8}</level> "
    "<cyan>{extra[component]: <16}</cyan> "
    "<level>{message}</level>{extra[fields]}"
)
LEVELS_BY_VERBOSITY: Final[tuple[LevelName, ...]] = (
    "WARNING",
    "INFO",
    "DEBUG",
    "TRACE",
)
EXTERNAL_MINIMUM_LEVEL: Final = "INFO"
REDACTED: Final = "[token hidden]"
TOKEN_PATTERNS: Final = (
    r"mfa\.[\w-]{80,}",
    r"[\w-]{23,28}\.[\w-]{6,7}\.[\w-]{27,}",
)
STDLIB_FRAME_FILES: Final = ("logging/__init__.py", "<frozen importlib._bootstrap>")
HIDDEN_EXTRAS: Final = frozenset({"component", "external", "fields"})
IPV4_PATTERN: Final = (
    r"\b(?:(?:25[0-5]|2[0-4]\d|1?\d?\d)\.){3}(?:25[0-5]|2[0-4]\d|1?\d?\d)\b"
)
IPV4_MAPPED_PREFIX: Final = "::ffff:"
IPV4_MAPPED_PATTERN: Final = rf"(?<![\w:])::[fF]{{4}}:{IPV4_PATTERN}"
IPV6_PATTERN: Final = (
    r"(?<![\w:])(?:[0-9A-Fa-f]{1,4}:){7}[0-9A-Fa-f]{1,4}(?![\w:])"
    r"|(?<![\w:])::(?:[0-9A-Fa-f]{1,4}:){0,6}[0-9A-Fa-f]{1,4}(?![\w:])"
    r"|(?<![\w:])(?:[0-9A-Fa-f]{1,4}:){1,7}:"
    r"(?:[0-9A-Fa-f]{1,4}(?::[0-9A-Fa-f]{1,4}){0,6})?(?![\w:])"
)
UNMASKED_ADDRESSES: Final = frozenset({"127.0.0.1", "0.0.0.0", "::1"})
ADDRESS_TAG_BYTES: Final = 3
ADDRESS_SALT_BYTES: Final = 16
LINK_PATTERN: Final = r"\b[A-Za-z][A-Za-z0-9+.-]{1,15}://[^\s'\"<>]+"
"""A link of any scheme (http, rtmp, rtsp, ws ...), up to whitespace or a quote."""
UNREADABLE_LINK: Final = "<link>"
LOGGED_PATH_CHARS: Final = 48

# -- the command line ------------------------------------------------------------

DEFAULT_WIDTH: Final = 1280
DEFAULT_HEIGHT: Final = 720
DEFAULT_FPS: Final = 30
DEFAULT_BITRATE: Final = 4_000_000
CLI_VERBOSITY_FLOOR: Final = 1
"""The command line logs at INFO by default: what plays and when it ends."""
EXIT_FAILED: Final = 1
