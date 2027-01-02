"""Logging for Straw Link, on loguru: no Discord token, link credential or query
string, or public address reaches the log."""

import hashlib
import logging
import re
import secrets
import sys
import traceback
from collections.abc import Callable
from typing import TYPE_CHECKING, TextIO, cast, override
from urllib.parse import urlsplit

from loguru import logger as _root

from strawberry_link.constants import (
    ADDRESS_SALT_BYTES,
    ADDRESS_TAG_BYTES,
    CONSOLE_FORMAT,
    EXTERNAL_MINIMUM_LEVEL,
    HIDDEN_EXTRAS,
    IPV4_MAPPED_PATTERN,
    IPV4_MAPPED_PREFIX,
    IPV4_PATTERN,
    IPV6_PATTERN,
    LEVELS_BY_VERBOSITY,
    LINK_PATTERN,
    LOGGED_PATH_CHARS,
    NO_COMPONENT,
    REDACTED,
    STDLIB_FRAME_FILES,
    TOKEN_PATTERNS,
    UNMASKED_ADDRESSES,
    UNREADABLE_LINK,
    LevelName,
)

if TYPE_CHECKING:
    from loguru import Logger, Record

type Log = Logger

_TOKEN = re.compile("|".join(TOKEN_PATTERNS))
_LINK = re.compile(LINK_PATTERN)
_ADDRESS = re.compile(f"{IPV4_MAPPED_PATTERN}|{IPV4_PATTERN}|{IPV6_PATTERN}")
_SALT = secrets.token_bytes(ADDRESS_SALT_BYTES)
_show_addresses = False


def get_logger(component: str) -> Log:
    return _root.bind(component=component)


def level_for_verbosity(verbose: int) -> LevelName:
    return LEVELS_BY_VERBOSITY[min(max(verbose, 0), len(LEVELS_BY_VERBOSITY) - 1)]


def configure_logging(
    level: LevelName, *, show_addresses: bool = False, sink: TextIO | None = None
) -> None:
    """Log to `sink` (stderr) at `level`, cleaned; standard-library loggers too."""
    global _show_addresses
    _show_addresses = show_addresses
    _root.remove()
    _ = _root.configure(extra={"component": NO_COMPONENT, "fields": ""}, patcher=_patch)
    _ = _root.add(
        sys.stderr if sink is None else sink,
        level=level,
        format=CONSOLE_FORMAT,
        filter=_Quiet(level),
        backtrace=True,
        diagnose=False,
    )
    logging.basicConfig(handlers=[_Intercept()], level=0, force=True)


def loggable(text: str) -> str:
    """`text` with each link stripped of credentials, query and fragment, its path
    cut short: for a log line."""
    return _LINK.sub(lambda m: _safely(_bare, m.group()), text)


def _safely(cut: Callable[[str], str], link: str) -> str:
    try:
        return cut(link)
    except ValueError:
        return UNREADABLE_LINK


def _bare(link: str) -> str:
    parts = urlsplit(link)
    netloc = parts.netloc.rpartition("@")[2]
    path = parts.path
    if len(path) > LOGGED_PATH_CHARS:
        path = path[:LOGGED_PATH_CHARS] + "..."
    return f"{parts.scheme}://{netloc}{path}"


def _address_tag(match: re.Match[str]) -> str:
    written = match.group(0)
    address = written
    if address.lower().startswith(IPV4_MAPPED_PREFIX):
        address = address[len(IPV4_MAPPED_PREFIX) :]
    if address in UNMASKED_ADDRESSES or address.startswith("127."):
        return written
    digest = hashlib.sha256(_SALT + address.encode()).hexdigest()
    return f"[ip {digest[: ADDRESS_TAG_BYTES * 2]}]"


def _clean(text: str) -> str:
    text = loggable(_TOKEN.sub(REDACTED, text))
    return text if _show_addresses else _ADDRESS.sub(_address_tag, text)


def _patch(record: "Record") -> None:
    caught = record["exception"]
    if caught is not None and caught.value is not None:
        # written into the message, where it is cleaned like the rest
        told = "".join(traceback.format_exception(caught.value)).rstrip()
        record["message"] = f"{record['message']}\n{told}"
        record["exception"] = None
    record["message"] = _clean(record["message"])
    extra = cast("dict[str, object]", record["extra"])
    for name, value in tuple(extra.items()):
        if isinstance(value, str) and name not in HIDDEN_EXTRAS:
            extra[name] = _clean(value)
    shown = {name: value for name, value in extra.items() if name not in HIDDEN_EXTRAS}
    extra["fields"] = (
        "  [" + " ".join(f"{k}={loggable(repr(v))}" for k, v in shown.items()) + "]"
        if shown
        else ""
    )


class _Quiet:
    """Drops the chatter of other libraries unless debugging."""

    def __init__(self, level: LevelName) -> None:
        self._debugging: bool = _root.level(level).no <= _root.level("DEBUG").no
        self._floor: int = _root.level(EXTERNAL_MINIMUM_LEVEL).no

    def __call__(self, record: "Record") -> bool:
        if not record["extra"].get("external"):
            return True
        return self._debugging or record["level"].no >= self._floor


class _Intercept(logging.Handler):
    """Hands standard-library records (aiohttp, asyncio) to loguru."""

    @override
    def emit(self, record: logging.LogRecord) -> None:
        try:
            level: str | int = _root.level(record.levelname).name
        except ValueError:
            level = record.levelno
        frame, depth = logging.currentframe(), 2
        while frame is not None and frame.f_code.co_filename.endswith(
            STDLIB_FRAME_FILES
        ):
            frame = frame.f_back
            depth += 1
        _root.bind(component=record.name, external=True).opt(
            depth=depth, exception=record.exc_info
        ).log(level, record.getMessage())
