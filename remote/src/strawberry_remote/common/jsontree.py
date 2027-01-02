"""Finding things in decoded JSON of a shape nobody promises, by key at any depth."""

from collections.abc import Iterator, Mapping

from pydantic import JsonValue


def walk_items(node: JsonValue) -> Iterator[tuple[str, JsonValue]]:
    """Every key and value, at any depth."""
    if isinstance(node, dict):
        for key, value in node.items():
            yield key, value
            yield from walk_items(value)
    elif isinstance(node, list):
        for value in node:
            yield from walk_items(value)


def first_value(node: JsonValue, key: str) -> JsonValue:
    """The first value under `key` anywhere in `node`, or None."""
    return next((value for name, value in walk_items(node) if name == key), None)


def all_values(node: JsonValue, key: str) -> list[JsonValue]:
    """Every value under `key` anywhere in `node`."""
    return [value for name, value in walk_items(node) if name == key]


def table_or_empty(node: JsonValue) -> Mapping[str, JsonValue]:
    """`node` if it is an object, else an empty one."""
    return node if isinstance(node, dict) else {}
