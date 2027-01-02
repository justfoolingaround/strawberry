"""Splitting a byte string into fragments that fit a budget."""

from __future__ import annotations

from collections.abc import Iterator


def partition(data: bytes, size: int) -> Iterator[bytes]:
    for start in range(0, len(data), size):
        yield data[start : start + size]


def split_for_fragments(data: bytes, budget: int) -> list[bytes]:
    """Chop `data` into fragments of at most `budget` bytes."""
    budget = max(1, budget)
    if len(data) <= budget:
        budget = max(1, -(-len(data) // 2))
    return list(partition(data, budget))
