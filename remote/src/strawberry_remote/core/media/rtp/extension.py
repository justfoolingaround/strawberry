"""The RFC 5285 one-byte header extension on video packets."""

from __future__ import annotations

import struct
import time
from typing import Annotated, ClassVar, final

from strawberry_remote.core.media.rtp.constants import (
    PLAYOUT_DELAY_ONLY,
    PROFILE,
)


def _text_element(value: str, fallback: str) -> bytes:
    """ASCII bytes of `value`, at most 16, or `fallback` when none remain."""
    encoded = value.encode("ascii", "ignore")[:16]
    return encoded or fallback.encode("ascii")[:16]


def _abs_send_time() -> bytes:
    """24-bit abs-send-time: milliseconds since the epoch, truncated."""
    return struct.pack(">I", int(time.time() * 1000) & 0xFFFFFF)[1:]


@final
class HeaderExtension:
    """Builds the extension block that precedes every video payload."""

    rich_default: Annotated[
        ClassVar[bool],
        "process-wide default for `rich`; `--no-rich-rtp-extension` clears it",
    ] = True

    def __init__(
        self,
        *,
        rich: bool | None = None,
        rid: str = "100",
        stream_type: str = "video",
        repaired: bool = False,
    ) -> None:
        self.rich = self.rich_default if rich is None else rich
        self.rid = rid
        self.stream_type = stream_type
        self.repaired = repaired
        self.transport_sequence = 0

    @property
    def size(self) -> int:
        """Bytes on the wire, preamble included. Does not advance anything."""
        return len(self.build(0))

    def build(self, transport_sequence: int) -> bytes:
        if not self.rich:
            return PLAYOUT_DELAY_ONLY

        block = bytearray()

        def element(ext_id: int, data: bytes) -> None:
            block.append((ext_id << 4) | (len(data) - 1))
            block.extend(data)

        element(2, b"\x00\x00\x00")
        element(3, _abs_send_time())
        element(4, b"\x00")
        element(5, struct.pack(">H", transport_sequence))
        element(6, b"\x00\x00\x00")
        element(7, b"\x01" if self.stream_type == "screen" else b"\x00")
        element(8, b"\x00" * 13)
        element(10, _text_element(self.stream_type, "video"))
        element(12 if self.repaired else 11, _text_element(self.rid, "100"))
        block.extend(b"\x00" * (-len(block) % 4))
        return PROFILE + struct.pack(">H", len(block) // 4) + bytes(block)

    def next(self) -> bytes:
        """The block for the next packet; advances the transport sequence."""
        block = self.build(self.transport_sequence)
        if self.rich:
            self.transport_sequence = (self.transport_sequence + 1) & 0xFFFF
        return block
