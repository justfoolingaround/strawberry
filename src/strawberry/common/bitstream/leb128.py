"""AV1 OBU primitives: leb128 and the (type, bytes) element."""

from __future__ import annotations


def leb128(value: int) -> bytes:
    """AV1's variable-length integer (AV1 spec 4.10.5), little-endian."""
    out = bytearray()
    while True:
        byte = value & 0x7F
        value >>= 7
        out.append(byte | (0x80 if value else 0x00))
        if not value:
            return bytes(out)


def read_leb128(data: bytes, pos: int) -> tuple[int, int]:
    """(value, bytes consumed) for a leb128 integer at `pos`."""
    value = 0
    for i in range(8):
        if pos + i >= len(data):
            raise ValueError("malformed leb128")
        byte = data[pos + i]
        value |= (byte & 0x7F) << (i * 7)
        if not byte & 0x80:
            return value, i + 1
    raise ValueError("malformed leb128")


def leb128_size(value: int) -> int:
    """Bytes :func:`leb128` would emit for `value`."""
    size = 1
    while value >= 0x80:
        value >>= 7
        size += 1
    return size


Obu = tuple[int, bytes]
ObuList = list[Obu]
