"""RTCP feedback must be named by payload type *and* format.

Payload type 205 is RTPFB, and its low five bits are a format field:
Generic NACK is format 1, transport-wide congestion control is format 15.
Naming it by the payload type alone made every congestion report Discord
sent look like a NACK, `parse_rtcp_nack` rejected it (format 15 is not 1),
and the retransmission path was entered and abandoned once per report:

    nack named nothing, not our video ssrc 4597 - not resending

The same trap exists on 206: PLI is format 1, FIR is format 4.
"""

import struct

import pytest

from strawberry_remote.core.media.feedback.rtcp import parse_rtcp_nack
from strawberry_remote.core.transport.stream_connection import rtcp_kind


def packet(pt, fmt, sender_ssrc=2, media_ssrc=4597, fci=b""):
    """A feedback packet: header, sender SSRC, media SSRC, FCI."""
    return (
        struct.pack(">BBH", 0x80 | fmt, pt, (4 + 4 + len(fci) + len(fci) % 4) // 4)
        + struct.pack(">II", sender_ssrc, media_ssrc)
        + fci
    )


@pytest.mark.parametrize(
    ("data", "kind"),
    [
        pytest.param(packet(205, 1), "NACK", id="nack"),
        pytest.param(packet(205, 15), "transport-cc", id="transport-cc"),
        pytest.param(packet(206, 1), "PLI", id="pli"),
        pytest.param(packet(206, 4), "FIR", id="fir"),
        pytest.param(packet(201, 0), "RR", id="receiver-report"),
        pytest.param(packet(200, 0), "SR", id="sender-report"),
        pytest.param(packet(204, 0), "APP", id="app"),
        pytest.param(b"\x12\x00\x03", None, id="not-rtcp"),
    ],
)
def test_format_is_part_of_the_name(data, kind):
    assert rtcp_kind(data) == kind


def test_transport_cc_is_not_parsed_as_a_nack_but_a_real_nack_is():
    """The exact regression: fmt 15 on 205 must yield no sequence numbers."""
    fci = struct.pack(">HH", 100, 0x0003)
    assert list(parse_rtcp_nack(packet(205, 15, fci=fci))) == []
    assert list(parse_rtcp_nack(packet(205, 1, fci=fci))) == [
        (4597, 100),
        (4597, 101),
        (4597, 102),
    ]
