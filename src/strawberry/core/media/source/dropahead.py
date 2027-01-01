"""Leaving undecoded the pictures a rate cut drops anyway, when none refers to them."""

import fractions
from collections.abc import Iterator
from typing import final

from strawberry.core.media.source.constants import (
    AVCC_VERSION,
    DROP_GRID_SLACK,
    DROP_RATIO_SLACK,
    H264_SLICE_TYPES,
)


def _nal_headers(data: bytes, length_size: int | None) -> Iterator[int]:
    """The first byte of each NAL unit: length-prefixed (MP4) or start codes."""
    if length_size is not None:
        at = 0
        while at + length_size < len(data):
            size = int.from_bytes(data[at : at + length_size], "big")
            at += length_size
            if size <= 0 or at + size > len(data):
                return
            yield data[at]
            at += size
        return
    at = data.find(b"\x00\x00\x01")
    while 0 <= at < len(data) - 3:
        yield data[at + 3]
        at = data.find(b"\x00\x00\x01", at + 3)


def _unreferenced(data: bytes, length_size: int | None) -> bool:
    """Whether every H.264 slice in a packet has nal_ref_idc 0: no other picture
    is predicted from it, so it can go undecoded (what skip_frame=NONREF does)."""
    slices = [
        h for h in _nal_headers(data, length_size) if h & 0x1F in H264_SLICE_TYPES
    ]
    return bool(slices) and all(h & 0x60 == 0 for h in slices)


def length_size(extradata: bytes | None) -> int | None:
    """How many bytes prefix each NAL in an MP4-style stream; None for start codes."""
    if extradata and len(extradata) > 4 and extradata[0] == AVCC_VERSION:
        return (extradata[4] & 0x03) + 1
    return None


@final
class DropAhead:
    """For a whole-number cut (60 to 30 keeps every other picture), the grid of
    pictures kept, learned from those the cadence keeps, tells which packets it
    will drop; those no picture refers to are not decoded at all."""

    def __init__(
        self,
        in_rate: fractions.Fraction,
        out_rate: fractions.Fraction,
        nal_length: int | None,
    ) -> None:
        ratio = float(in_rate / out_rate)
        whole = round(ratio)
        self._step: int = (
            whole if whole >= 2 and abs(ratio - whole) <= DROP_RATIO_SLACK else 0
        )
        self._period: float = 1.0 / float(in_rate)
        self._nal_length: int | None = nal_length
        self._anchor: float | None = None
        self.skipped: int = 0

    @property
    def active(self) -> bool:
        return self._step > 0

    def _slot(self, seconds: float) -> int | None:
        """Which input picture after the anchor `seconds` is, if it is on the grid."""
        if self._anchor is None:
            return None
        steps = (seconds - self._anchor) / self._period
        slot = round(steps)
        return slot if abs(steps - slot) <= DROP_GRID_SLACK else None

    def kept(self, seconds: float | None) -> None:
        """The cadence kept the picture at `seconds`: re-anchor if it is off the grid
        (the first one, a seek, a jump in the timestamps)."""
        if seconds is None or not self.active:
            return
        slot = self._slot(seconds)
        if slot is None or slot % self._step:
            self._anchor = seconds

    def skip(self, seconds: float | None, data: bytes) -> bool:
        """Whether the packet shown at `seconds` can go undecoded: on the grid, not
        a kept slot, and referred to by nothing. Anything unsure is decoded."""
        if seconds is None or not self.active:
            return False
        slot = self._slot(seconds)
        if slot is None or slot <= 0 or slot % self._step == 0:
            return False
        if not _unreferenced(data, self._nal_length):
            return False
        self.skipped += 1
        return True
