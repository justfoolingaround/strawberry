"""Every command that reaches the player leaves a line saying what was asked."""

import functools
import inspect
from collections.abc import Awaitable, Callable
from typing import cast
from urllib.parse import urlsplit, urlunsplit

from pydantic import BaseModel

from strawberry.common.logs import get_logger, is_private

logger = get_logger("command")


def command[**P, R](function: Callable[P, R]) -> Callable[P, R]:
    signature = inspect.signature(function)

    @functools.wraps(function)
    def traced(*args: P.args, **kwargs: P.kwargs) -> R:
        _record(function.__name__, signature, args, kwargs)
        return function(*args, **kwargs)

    return traced


def async_command[**P, R](
    function: Callable[P, Awaitable[R]],
) -> Callable[P, Awaitable[R]]:
    signature = inspect.signature(function)

    @functools.wraps(function)
    async def traced(*args: P.args, **kwargs: P.kwargs) -> R:
        _record(function.__name__, signature, args, kwargs)
        return await function(*args, **kwargs)

    return traced


def _record(
    name: str,
    signature: inspect.Signature,
    args: tuple[object, ...],
    kwargs: dict[str, object],
) -> None:
    bound = cast("dict[str, object]", signature.bind(*args, **kwargs).arguments)
    asked = [
        f"{key}={_brief(value)}"
        for key, value in bound.items()
        if key != "self" and value is not None
    ]
    if is_private():
        logger.info("{} (arguments hidden)", name)
        return
    logger.info("{} {}", name, " ".join(asked) if asked else "(no arguments)")


def _brief(value: object) -> str:
    if isinstance(value, BaseModel):
        shown = cast("dict[str, object]", value.model_dump(exclude_none=True))
        return ", ".join(f"{key}={_brief(item)}" for key, item in shown.items())
    if isinstance(value, str) and value.startswith(("http://", "https://")):
        parts = urlsplit(value)
        return urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))
    return repr(value) if isinstance(value, str) else str(value)
