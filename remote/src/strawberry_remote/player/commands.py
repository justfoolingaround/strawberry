"""Every command that reaches the player leaves a line saying what was asked."""

import functools
import inspect
from collections.abc import Awaitable, Callable, Iterable, Mapping
from typing import cast

from pydantic import BaseModel, SecretBytes, SecretStr

from strawberry_remote.common.logs import get_logger, is_private
from strawberry_remote.common.privacy import loggable
from strawberry_remote.player.constants import BRIEF_ITEMS, BRIEF_TEXT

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
    """`value` as a log may show it: no query strings, passwords, magnet trackers
    or secrets, at any depth, and long lists and texts cut short."""
    if isinstance(value, SecretStr | SecretBytes):
        return "<secret>"
    if isinstance(value, BaseModel):
        return _brief(_fields(value))
    if isinstance(value, Mapping):
        pairs = cast("Mapping[object, object]", value).items()
        return "{" + ", ".join(f"{key}={_brief(item)}" for key, item in pairs) + "}"
    if isinstance(value, list | tuple | set | frozenset):
        items = list(cast("Iterable[object]", value))
        shown = [_brief(item) for item in items[:BRIEF_ITEMS]]
        if len(items) > BRIEF_ITEMS:
            shown.append(f"... {len(items) - BRIEF_ITEMS} more")
        return "[" + ", ".join(shown) + "]"
    if isinstance(value, str):
        return _brief_text(value)
    return str(value)


def _fields(model: BaseModel) -> dict[str, object]:
    """The set fields of `model`, as values (secrets stay wrapped)."""
    return {
        name: getattr(model, name)
        for name in type(model).model_fields
        if getattr(model, name) is not None
    }


def _brief_text(text: str) -> str:
    linked = loggable(text)
    if len(linked) > BRIEF_TEXT:
        linked = linked[:BRIEF_TEXT] + "..."
    return linked if linked != text or "://" in text else repr(linked)
