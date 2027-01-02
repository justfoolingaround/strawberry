"""Constants of strawberry_remote.common."""

import re
from typing import Literal

type LevelName = Literal["TRACE", "DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]

LOG_ROTATION = "10 MB"

LOG_RETENTION_FILES = 5

LOG_COMPRESSION = "gz"

LOG_ENCODING = "utf-8"

NO_COMPONENT = "-"

CONSOLE_FORMAT = (
    "<green>{time:HH:mm:ss.SSS}</green> "
    "<level>{level: <8}</level> "
    "<cyan>{extra[component]: <16}</cyan> "
    "<level>{message}</level>{extra[fields]}"
)

FILE_FORMAT = (
    "{time:YYYY-MM-DD HH:mm:ss.SSS} {level: <8} "
    "{extra[component]: <16} {message}{extra[fields]}"
)

LEVELS_BY_VERBOSITY: tuple[LevelName, ...] = ("WARNING", "INFO", "DEBUG", "TRACE")

EXTERNAL_MINIMUM_LEVEL = "INFO"

REDACTED = "[token hidden]"

TOKEN_PATTERNS = (
    r"mfa\.[\w-]{80,}",
    r"[\w-]{23,28}\.[\w-]{6,7}\.[\w-]{27,}",
)

STDLIB_FRAME_FILES = ("logging/__init__.py", "<frozen importlib._bootstrap>")

PRIVATE_TEXT = "(private)"
"""What a title or link is logged as while incognito."""

HIDDEN_EXTRAS = frozenset({"component", "external", "fields", "play_token"})

IPV4_PATTERN = r"\b(?:(?:25[0-5]|2[0-4]\d|1?\d?\d)\.){3}(?:25[0-5]|2[0-4]\d|1?\d?\d)\b"

IPV4_MAPPED_PREFIX = "::ffff:"

IPV4_MAPPED_PATTERN = rf"(?<![\w:])::[fF]{{4}}:{IPV4_PATTERN}"

IPV6_PATTERN = (
    r"(?<![\w:])(?:[0-9A-Fa-f]{1,4}:){7}[0-9A-Fa-f]{1,4}(?![\w:])"
    r"|(?<![\w:])::(?:[0-9A-Fa-f]{1,4}:){0,6}[0-9A-Fa-f]{1,4}(?![\w:])"
    r"|(?<![\w:])(?:[0-9A-Fa-f]{1,4}:){1,7}:"
    r"(?:[0-9A-Fa-f]{1,4}(?::[0-9A-Fa-f]{1,4}){0,6})?(?![\w:])"
)

UNMASKED_ADDRESSES = frozenset({"127.0.0.1", "0.0.0.0", "::1"})

ADDRESS_TAG_BYTES = 3

ADDRESS_SALT_BYTES = 16

LINK_PATTERN = re.compile(r"\b[A-Za-z][A-Za-z0-9+.-]{1,15}://[^\s'\"<>]+")
"""A link of any scheme (http, rtmp, rtsp, ws ...), up to whitespace or a quote."""

MAGNET_PATTERN = re.compile(r"\bmagnet:\?[^\s'\"<>]+", re.IGNORECASE)
"""A magnet link, trackers and all."""

UNREADABLE_LINK = "<link>"
"""What a link too malformed to take apart is shown and logged as."""

MAGNET_HASH_CHARS = 8
"""How much of a magnet's info hash is kept, to tell two apart."""

HIDDEN_MAGNET_HASH = "?"
"""What stands for a magnet's hash when it names none."""

LOGGED_PATH_CHARS = 48
"""How much of a link's path a log line keeps."""
