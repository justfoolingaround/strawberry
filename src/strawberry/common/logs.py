"""Logging for the whole project, built on loguru."""

import contextvars
import hashlib
import logging
import re
import secrets
import sys
import threading
import traceback
import types
from collections.abc import Callable, Generator
from contextlib import AbstractContextManager, contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, cast, override

from loguru import logger as _root

from strawberry.common.constants import (
    ADDRESS_SALT_BYTES,
    ADDRESS_TAG_BYTES,
    CONSOLE_FORMAT,
    EXTERNAL_MINIMUM_LEVEL,
    FILE_FORMAT,
    HIDDEN_EXTRAS,
    IPV4_MAPPED_PATTERN,
    IPV4_MAPPED_PREFIX,
    IPV4_PATTERN,
    IPV6_PATTERN,
    LEVELS_BY_VERBOSITY,
    LOG_COMPRESSION,
    LOG_ENCODING,
    LOG_RETENTION_FILES,
    LOG_ROTATION,
    NO_COMPONENT,
    PRIVATE_TEXT,
    REDACTED,
    STDLIB_FRAME_FILES,
    TOKEN_PATTERNS,
    UNMASKED_ADDRESSES,
    LevelName,
)
from strawberry.common.models import Frozen
from strawberry.common.privacy import loggable

if TYPE_CHECKING:
    from loguru import Logger, Record

type Log = Logger

_TOKEN = re.compile("|".join(TOKEN_PATTERNS))
_ADDRESS = re.compile(f"{IPV4_MAPPED_PATTERN}|{IPV4_PATTERN}|{IPV6_PATTERN}")
_SALT = secrets.token_bytes(ADDRESS_SALT_BYTES)
_show_addresses = False
_playing: tuple[int, dict[str, str | int | float]] = (0, {})
_play_count = 0
_private = False


class LogSettings(Frozen):
    level: LevelName = "WARNING"
    file: Annotated[Path | None, "also write to this file, rotated and compressed"] = (
        None
    )
    structured: Annotated[bool, "write the file as one JSON object per line"] = False
    show_addresses: Annotated[
        bool, "keep IP addresses in the log; by default each is a short stable tag"
    ] = False


def level_for_verbosity(verbose: int) -> LevelName:
    return LEVELS_BY_VERBOSITY[min(max(verbose, 0), len(LEVELS_BY_VERBOSITY) - 1)]


def settings_from_cli(
    verbose: int, log_file: Path | None, structured: bool, show_addresses: bool = False
) -> LogSettings:
    return LogSettings(
        level=level_for_verbosity(verbose),
        file=log_file,
        structured=structured,
        show_addresses=show_addresses,
    )


def get_logger(component: str) -> Log:
    return _root.bind(component=component)


def configure_logging(settings: LogSettings) -> None:
    global _show_addresses
    _show_addresses = settings.show_addresses
    _root.remove()
    _ = _root.configure(
        extra={"component": NO_COMPONENT, "fields": ""},
        patcher=_patch,
    )
    _ = _root.add(
        sys.stderr,
        level=settings.level,
        format=CONSOLE_FORMAT,
        filter=_Quiet(settings.level),
        backtrace=True,
        diagnose=False,
    )
    if settings.file is not None:
        _ = _root.add(
            settings.file,
            level=settings.level,
            format=FILE_FORMAT,
            filter=_Quiet(settings.level),
            rotation=LOG_ROTATION,
            retention=LOG_RETENTION_FILES,
            compression=LOG_COMPRESSION,
            encoding=LOG_ENCODING,
            serialize=settings.structured,
            enqueue=True,
            backtrace=True,
            diagnose=False,
        )
    logging.basicConfig(handlers=[_Intercept()], level=0, force=True)
    _install_crash_hooks()


def _address_tag(match: re.Match[str]) -> str:
    written = match.group(0)
    address = written
    if address.lower().startswith(IPV4_MAPPED_PREFIX):
        address = address[len(IPV4_MAPPED_PREFIX) :]
    if address in UNMASKED_ADDRESSES or address.startswith("127."):
        return written
    digest = hashlib.sha256(_SALT + address.encode()).hexdigest()
    return f"[ip {digest[: ADDRESS_TAG_BYTES * 2]}]"


def _current_play(record: "Record") -> None:
    """Give a line from an older play's context what is playing now.

    Socket callbacks keep the context of when the socket opened, which is
    the first item of a session; without this they name that item forever.
    """
    extra = cast("dict[str, object]", record["extra"])
    token = extra.get("play_token")
    if token is None or token == _playing[0]:
        return
    for name in tuple(extra):
        if name in _playing[1] or name == "item" or name == "item_id":
            _ = extra.pop(name)
    extra.update(_playing[1])
    extra["play_token"] = _playing[0]


def _patch(record: "Record") -> None:
    _current_play(record)
    if _private:
        extra = cast("dict[str, object]", record["extra"])
        if "item" in extra:
            extra["item"] = PRIVATE_TEXT
    _inline_exception(record)
    _hide_tokens(record)


def _inline_exception(record: "Record") -> None:
    """Write a logged exception (and what caused it) into the message, where it is
    cleaned like the rest: its text can hold links, tokens and addresses."""
    caught = record["exception"]
    if caught is None or caught.value is None:
        return
    told = "".join(traceback.format_exception(caught.value)).rstrip()
    record["message"] = f"{record['message']}\n{told}"
    record["exception"] = None


def _clean(text: str) -> str:
    text = loggable(_TOKEN.sub(REDACTED, text))
    return text if _show_addresses else _ADDRESS.sub(_address_tag, text)


def _hide_tokens(record: "Record") -> None:
    record["message"] = _clean(record["message"])
    extra = cast("dict[str, object]", record["extra"])
    for name, value in tuple(extra.items()):
        # the structured log writes the extras as they are, not their summary
        if isinstance(value, str) and name not in HIDDEN_EXTRAS:
            extra[name] = _clean(value)
    shown = {name: value for name, value in extra.items() if name not in HIDDEN_EXTRAS}
    extra["fields"] = (
        "  ["
        + " ".join(f"{name}={loggable(repr(value))}" for name, value in shown.items())
        + "]"
        if shown
        else ""
    )


def context(**fields: str | int | float) -> AbstractContextManager[None]:
    return _root.contextualize(**fields)


def set_private(on: bool) -> None:
    """While on, what is being watched is kept out of the log."""
    global _private
    _private = on


def is_private() -> bool:
    return _private


def hidden(text: str) -> str:
    """`text`, or a stand-in while private: for a title or link in a log line."""
    return PRIVATE_TEXT if _private else text


@contextmanager
def playing(**fields: str | int | float) -> Generator[None]:
    """`context` for one item's play: lines logged from a context captured earlier
    (socket callbacks) are rewritten to name this item, not the one that opened them."""
    global _playing, _play_count
    before = _playing
    _play_count += 1
    _playing = (_play_count, fields)
    try:
        with _root.contextualize(play_token=_play_count, **fields):
            yield
    finally:
        _playing = before


def context_thread(
    target: Callable[..., object], *args: object, name: str | None = None
) -> threading.Thread:
    snapshot = contextvars.copy_context()
    return threading.Thread(
        target=snapshot.run, args=(target, *args), name=name, daemon=True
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
    """Hands standard-library records (aiohttp, uvicorn, asyncio, yt-dlp) to loguru."""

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


def _install_crash_hooks() -> None:
    log = get_logger("crash")

    def process_died(
        kind: type[BaseException],
        error: BaseException,
        trace: types.TracebackType | None,
    ) -> None:
        log.opt(exception=(kind, error, trace)).critical("unhandled exception")

    def thread_died(args: threading.ExceptHookArgs) -> None:
        if args.exc_type is SystemExit or args.exc_value is None:
            return
        name = args.thread.name if args.thread else "unknown"
        log.opt(exception=(args.exc_type, args.exc_value, args.exc_traceback)).critical(
            "thread {} died", name
        )

    sys.excepthook = process_died
    threading.excepthook = thread_died
