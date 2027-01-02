"""Reading values from data nobody promises the shape of.

Each function takes anything and gives back the type asked for, or None (or 0)
when the value is not that: a missing or odd field is "no answer", never an
error. The `Optional...` aliases plug them into pydantic models.
"""

from typing import Annotated

from pydantic import BeforeValidator, JsonValue

from strawberry_remote.common.logs import get_logger

logger = get_logger("tolerant")


def text_or_none(value: object) -> str | None:
    """A non-empty string, else None."""
    return value if isinstance(value, str) and value else None


def nonblank_text_or_none(value: object) -> str | None:
    """A string with something other than whitespace in it, else None."""
    return value if isinstance(value, str) and value.strip() else None


def count_or_none(value: object) -> int | None:
    """A whole number that is not negative, else None (a boolean is not one)."""
    return value if type(value) is int and value >= 0 else None


def number_or_none(value: object) -> int | float | None:
    """An integer or a float, else None."""
    return value if isinstance(value, int | float) else None


def whole_number_or_none(value: object) -> int | None:
    """An integer, or a string of digits read as one, else None."""
    if isinstance(value, str) and value.isdigit():
        return int(value)
    return value if isinstance(value, int) else None


def list_or_none(value: JsonValue) -> JsonValue:
    """The list itself, else None (the model then validates it)."""
    return value if isinstance(value, list) else None


def dict_or_none(value: JsonValue) -> JsonValue:
    """The object itself, else None (the model then validates it)."""
    return value if isinstance(value, dict) else None


def snowflake_as_int(value: object) -> int:
    """A Discord id as a number (ids sort by time), 0 when it is not one."""
    try:
        return int(str(value))
    except ValueError:
        logger.debug("not a snowflake: {!r}", value)
        return 0


type OptionalText = Annotated[str | None, BeforeValidator(text_or_none)]
type OptionalNonBlankText = Annotated[
    str | None, BeforeValidator(nonblank_text_or_none)
]
type OptionalCount = Annotated[int | None, BeforeValidator(count_or_none)]
type OptionalNumber = Annotated[float | None, BeforeValidator(number_or_none)]
type OptionalWholeNumber = Annotated[int | None, BeforeValidator(whole_number_or_none)]
