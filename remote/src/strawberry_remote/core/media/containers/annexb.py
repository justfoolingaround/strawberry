"""Annex B: the framing H.264 and H.265 arrive in.

No length prefix - a NAL unit ends where the next start code begins, which is
why emulation prevention bytes exist. Not a wire format: RTP carries NAL units
and never a start code.
"""

from collections.abc import Iterator

from strawberry_remote.core.media.codecs.specs import NalSpec, nal_type
from strawberry_remote.core.media.containers.constants import (
    NAL_START_CODE,
)


def split_annex_b(payload: bytes) -> list[bytes]:
    """NAL units out of an Annex B buffer, start codes stripped."""
    units: list[bytes] = []
    pieces = payload.split(NAL_START_CODE)
    last = len(pieces) - 1
    for index, unit in enumerate(pieces):
        if not unit:
            continue
        if index != last and unit.endswith(b"\x00"):
            unit = unit[:-1]
        if unit:
            units.append(unit)
    return units


class NalPacketIterator:
    """Splits an Annex B stream into access units of NAL units."""

    def __init__(self, spec: NalSpec) -> None:
        self.spec: NalSpec = spec
        self.buffer: bytes = b""
        self.access_unit: list[bytes] = []

    def iter_access_units(self, chunk: bytes) -> Iterator[list[bytes]]:
        frames: list[bytes] = []
        if chunk:
            self.buffer += chunk
            *frames, self.buffer = self.buffer.split(NAL_START_CODE)
        else:
            # The end: the last NAL unit has no start code after it to end it.
            frames, self.buffer = [self.buffer], b""

        for frame in frames:
            if frame and frame[-1] == 0:
                frame = frame[:-1]

            if not frame:
                continue

            if nal_type(self.spec, frame) == self.spec.access_unit_delimiter:
                if self.access_unit:
                    yield self.access_unit
                    self.access_unit = []
                self.access_unit.append(frame)
            else:
                self.access_unit.append(frame)

        if not chunk and self.access_unit:
            yield self.access_unit
            self.access_unit = []
