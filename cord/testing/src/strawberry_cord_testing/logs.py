"""Capture what the code under test logs, through loguru."""

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field

from loguru import logger

TRACEBACK_LINE = "Traceback (most recent call last):"


@dataclass(frozen=True)
class Entry:
    level: str
    message: str
    component: str
    has_exception: bool


@dataclass
class Captured:
    records: list[Entry] = field(default_factory=list)

    @property
    def messages(self) -> list[str]:
        return [entry.message for entry in self.records]

    @property
    def text(self) -> str:
        return "\n".join(self.messages)

    def at(self, level: str) -> list[Entry]:
        return [entry for entry in self.records if entry.level == level]


@contextmanager
def capture_logs(level: str = "TRACE") -> Iterator[Captured]:
    captured = Captured()

    def keep(message) -> None:
        record = message.record
        captured.records.append(
            Entry(
                level=record["level"].name,
                message=record["message"],
                component=record["extra"].get("component", "-"),
                # once logging is configured, a traceback is written into the
                # message (where it is cleaned) rather than kept beside it
                has_exception=record["exception"] is not None
                or TRACEBACK_LINE in record["message"],
            )
        )

    handler = logger.add(keep, level=level, format="{message}")
    try:
        yield captured
    finally:
        logger.remove(handler)
