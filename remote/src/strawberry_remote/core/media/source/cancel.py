"""Letting go of a wait for media: a sender that is skipped or stopped must not
sit in a buffer until a stalled source sends something or fails."""

import contextlib
import threading
from collections.abc import Callable, Generator
from typing import final


class ReadCancelled(Exception):
    """A wait for media was given up: the thread reading was told to let go."""


@final
class _Scope(threading.local):
    def __init__(self) -> None:
        self.cancelled: Callable[[], bool] | None = None


_scope = _Scope()


@contextlib.contextmanager
def give_up_when(cancelled: Callable[[], bool]) -> Generator[None]:
    """On this thread, waits for media raise `ReadCancelled` once `cancelled()`."""
    previous, _scope.cancelled = _scope.cancelled, cancelled
    try:
        yield
    finally:
        _scope.cancelled = previous


def given_up() -> bool:
    """Whether this thread was told to stop waiting for media."""
    check = _scope.cancelled
    return check is not None and check()
