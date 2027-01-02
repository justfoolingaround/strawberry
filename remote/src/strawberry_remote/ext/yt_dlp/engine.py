"""Asking yt-dlp, the way its command line would, and reporting its refusals."""

import sys
from collections.abc import Mapping
from functools import cache
from threading import Lock
from time import monotonic
from typing import Protocol, Self, cast, final, runtime_checkable

import yt_dlp
from strawberry_remote.common.logs import get_logger
from strawberry_remote.core.media.source.resolved import brief
from strawberry_remote.core.media.source.source import NoSuchStream
from yt_dlp.utils import YoutubeDLError

logger = get_logger("sources.ytdlp")


class _Session(Protocol):
    """The part of `yt_dlp.YoutubeDL` used here (the library ships no types)."""

    def __enter__(self) -> Self: ...

    def __exit__(self, *exc: object) -> None: ...

    def extract_info(self, url: str, *, download: bool) -> object: ...


@final
class _Chatter:
    """yt-dlp's own messages, kept out of the terminal and into our log."""

    def debug(self, msg: str) -> None:
        logger.trace("yt-dlp: {}", brief(msg))

    def info(self, msg: str) -> None:
        logger.debug("yt-dlp: {}", brief(msg))

    def warning(self, msg: str) -> None:
        logger.debug("yt-dlp warned: {}", brief(msg))

    def error(self, msg: str) -> None:
        logger.debug("yt-dlp failed: {}", brief(msg))


@runtime_checkable
class _ParsedOptions(Protocol):
    @property
    def ydl_opts(self) -> Mapping[str, object]: ...


@runtime_checkable
class _Library(Protocol):
    def YoutubeDL(self, params: Mapping[str, object], /) -> _Session: ...
    def parse_options(self) -> object: ...


def _library(module: object) -> _Library:
    if isinstance(module, _Library):
        return module
    raise ResolveFailed("yt-dlp is missing its extraction API")


_config_lock = Lock()


@cache
def _configured() -> Mapping[str, object]:
    """Read the same user configuration as the yt-dlp command line."""
    # Giving parse_options an explicit argument list disables user configuration.
    saved = sys.argv
    sys.argv = [sys.argv[0]]
    try:
        parsed = _library(yt_dlp).parse_options()
    finally:
        sys.argv = saved
    if not isinstance(parsed, _ParsedOptions):
        raise ResolveFailed("yt-dlp did not return its configuration")
    return parsed.ydl_opts


def extract(url: str, options: Mapping[str, object]) -> object:
    """Simulate a download to make yt-dlp check the chosen formats."""
    with _config_lock:
        configured = _configured()
    merged = _extractor_args(configured, options)
    ours = {
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "logger": _Chatter(),
        "simulate": True,
    }
    started = monotonic()
    factory = _library(yt_dlp).YoutubeDL
    try:
        with factory({**configured, **ours, **options, **merged}) as session:
            return session.extract_info(url, download=True)
    except YoutubeDLError as exc:
        logger.error("yt-dlp extraction failed ({})", type(exc).__name__)
        raise ResolveFailed(_reason(str(exc))) from None
    finally:
        logger.debug("yt-dlp extraction took {:.3f}s", monotonic() - started)


def _extractor_args(
    configured: Mapping[str, object], options: Mapping[str, object]
) -> dict[str, object]:
    """Our extractor arguments added to the user's, which they never replace."""
    ours = _mapping(options.get("extractor_args"))
    if not ours:
        return {}
    merged: dict[str, dict[str, object]] = {}
    for source in (_mapping(configured.get("extractor_args")), ours):
        for extractor, args in source.items():
            merged.setdefault(extractor, {}).update(_mapping(args))
    return {"extractor_args": merged}


def _mapping(value: object) -> Mapping[str, object]:
    """`value` when it is a mapping (yt-dlp's options are keyed by text), else empty."""
    return cast("Mapping[str, object]", value) if isinstance(value, Mapping) else {}


@final
class ResolveFailed(NoSuchStream):
    """yt-dlp said no, or is not there."""


def _reason(stderr: str) -> str:
    """The sentence yt-dlp is complaining with, out of its stderr."""
    for line in stderr.splitlines():
        line = line.strip()
        if line.startswith("ERROR:"):
            message = line.removeprefix("ERROR:").strip()
            if message.startswith("[") and "]" in message:
                _, _, rest = message.partition("]")
                _, _, tail = rest.partition(": ")
                message = tail or rest.strip()
            return message
    return stderr.strip().splitlines()[-1] if stderr.strip() else "unknown error"
