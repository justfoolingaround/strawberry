"""Constants of strawberry_remote.core.media.rtp."""

import struct

PROFILE = b"\xbe\xde"

PREAMBLE_SIZE = 4

PLAYOUT_DELAY_ONLY = bytes((0xBE, 0xDE, 0x00, 0x01, 0x51, 0x00, 0x00, 0x00))

RTP_HEADER_SIZE = 12

MTU = 1200

TRANSPORT_OVERHEAD = 16 + 4

FIXED = struct.Struct(">BBHII")

SEQUENCE_MODULO = 1 << 16

TIMESTAMP_MODULO = 1 << 32
