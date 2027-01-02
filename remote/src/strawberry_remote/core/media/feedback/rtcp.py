"""RTCP: the control half of RTP.

The payload type alone does not identify a packet: 205 is RTPFB, whose low
five bits are a *format* (1 Generic NACK, 15 transport-cc), and 206 is PSFB
(1 PLI, 4 FIR). Reading the type and ignoring the format made every congestion
report look like packet loss.
"""

from collections.abc import Iterator
from typing import NamedTuple

from strawberry_remote.core.media.feedback.constants import (
    HEADER,
    MAX_UINT32,
    NACK_ENTRY,
    NTP_EPOCH_MS,
    RTCP_FEEDBACK_NAMES,
    RTCP_GENERIC_NACK,
    RTCP_NAMES,
    RTCP_RTPFB,
    RTCP_SR,
    SENDER_REPORT,
    SSRC,
)


class _CommonHeader(NamedTuple):
    first_byte: int
    payload_type: int
    length: int


class _NackEntry(NamedTuple):
    """One lost packet and the sixteen after it, as a bitmask."""

    pid: int
    blp: int


def rtcp_kind(data: bytes) -> "str | None":
    """Name an RTCP packet, or None if it is not one."""
    if len(data) < 2:
        return None
    payload_type = data[1]
    fmt = data[0] & 0x1F
    named = RTCP_FEEDBACK_NAMES.get((payload_type, fmt))
    if named is not None:
        return named
    return RTCP_NAMES.get(payload_type)


def parse_rtcp_nack(body: bytes) -> Iterator[tuple[int, int]]:
    """Yield `(media_ssrc, sequence)` for the packets a NACK asks for."""
    if len(body) < HEADER.size + 2 * SSRC.size:
        return
    header = _CommonHeader._make(HEADER.unpack_from(body))
    if (
        header.payload_type != RTCP_RTPFB
        or header.first_byte & 0x1F != RTCP_GENERIC_NACK
    ):
        return

    ssrc_at = HEADER.size + SSRC.size
    media_ssrc = int.from_bytes(body[ssrc_at : ssrc_at + SSRC.size], "big")
    offset = HEADER.size + 2 * SSRC.size
    while offset + NACK_ENTRY.size <= len(body):
        entry = _NackEntry._make(NACK_ENTRY.unpack_from(body, offset))
        for sequence in _requested(entry):
            yield media_ssrc, sequence
        offset += NACK_ENTRY.size


def _requested(entry: _NackEntry) -> Iterator[int]:
    yield entry.pid
    for bit in range(16):
        if entry.blp & (1 << bit):
            yield (entry.pid + bit + 1) & 0xFFFF


def sender_report(
    ssrc: int,
    rtp_timestamp: int,
    packets_sent: int,
    octets_sent: int,
    wall_clock_ms: int,
) -> bytes:
    """An RFC 3550 Sender Report: 28 bytes, no report blocks."""
    seconds = (wall_clock_ms - NTP_EPOCH_MS) / 1000.0
    whole = int(seconds)
    fraction = int((seconds - whole) * MAX_UINT32)
    return SENDER_REPORT.pack(
        0x80,
        RTCP_SR,
        0x00,
        0x06,
        ssrc,
        whole,
        fraction & MAX_UINT32,
        rtp_timestamp,
        packets_sent & MAX_UINT32,
        octets_sent & MAX_UINT32,
    )
