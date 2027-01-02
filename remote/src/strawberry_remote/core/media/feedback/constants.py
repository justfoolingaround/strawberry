"""Constants of strawberry_remote.core.media.feedback."""

import struct

RTCP_SR = 200

RTCP_RR = 201

RTCP_RTPFB = 205

RTCP_PSFB = 206

RTCP_GENERIC_NACK = 1

RTCP_TRANSPORT_CC = 15

RTCP_PLI = 1

RTCP_FIR = 4

RTCP_HEADER_LEN = 8

NTP_EPOCH_MS = -2_208_988_800_000

MAX_UINT32 = 0xFFFFFFFF

SENDER_REPORT = struct.Struct(">BBBBIIIIII")

HEADER = struct.Struct(">BBH")

SSRC = struct.Struct(">I")

NACK_ENTRY = struct.Struct(">HH")

RTCP_NAMES: "dict[int, str]" = {
    RTCP_SR: "SR",
    RTCP_RR: "RR",
    202: "SDES",
    203: "BYE",
    204: "APP",
    207: "REMB",
    64: "FIR",
}

RTCP_FEEDBACK_NAMES: "dict[tuple[int, int], str]" = {
    (RTCP_RTPFB, RTCP_GENERIC_NACK): "NACK",
    (RTCP_RTPFB, RTCP_TRANSPORT_CC): "transport-cc",
    (RTCP_PSFB, RTCP_PLI): "PLI",
    (RTCP_PSFB, RTCP_FIR): "FIR",
}

RTX_CACHE_MAX_PACKETS = 16384

RTX_MAX_PER_NACK = 64

RTX_MAX_PER_SECOND = 400
