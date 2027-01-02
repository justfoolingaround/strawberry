"""From the repo root, run .venv/bin/python -B path/to/gen_wire.py.

The Python it imports left the repository when Straw Player took over: run it in a
checkout of commit 9754ebf. The JSON beside it is what the Rust tests read."""
import json
from pathlib import Path
from types import SimpleNamespace
from threading import Lock
from strawberry.core.media.feedback.rtx import RtxCache, CachedPacket
from strawberry.core.transport.base_connection import BaseConnection
from unittest.mock import patch

from strawberry.common.bitstream.leb128 import leb128
from strawberry.core.media.frames import AccessUnit, FrameData
from strawberry.core.media.packetize import OpusPacketizer, video_packetizer
from strawberry.core.media.rtp.header import RtpHeader
from strawberry.core.media.rtp.extension import HeaderExtension
from strawberry.core.media.feedback.rtcp import sender_report
from strawberry.core.transport.base_connection import encrypt_rtp, AES_TRANSPORT_MODE, TRANSPORT_MODE

cases = []
def case(codec, data, budget=1120, resolution=None, plain=b""):
    p = OpusPacketizer() if codec == "opus" else video_packetizer(codec)
    if resolution:
        p.resolution = resolution
    frame = AccessUnit.from_annex_b(data) if codec.startswith("H") else FrameData(data, plain)
    cases.append([codec, data.hex(), budget, resolution, plain.hex(),
                  [x.hex() for x in p.packetize(frame, budget)]])

for codec, headers in [("H264", [9, 6, 103, 104, 101]), ("H265", [70, 78, 64, 66, 68, 39])]:
    case(codec, b"".join(b"\0\0\0\1" + bytes([h, 11]) for h in headers) + b"x"*2500)
    for n in (1118, 1119):
        case(codec, bytes([headers[-1], 11])+b"y"*n)
case("VP8", b"x"*2500)
case("VP9", b"\x82"+b"x"*2500, resolution=(640,360), plain=b"\x86")
case("VP9", b"\xb2abc")
case("opus", b"\xf8\xff\xfe")
case("AV1", b"\x12\0\x42\0\x7a\0")
for budget in [12, 150, 1120]:
    n = budget*2+7
    case("AV1", b"\x12\0\x0a\1s\x2e\x08\1m\x1a\1f\x32"+leb128(n)+b"t"*n+b"\x30end", budget)
report = sender_report(42, 1234, 3, 456, 1700000000123)
packets = []
def add(header, body):
    packets.append([(header+body).hex(), *[encrypt_rtp(header, body, bytes(range(32)), 0x81234567, m).hex()
                                          for m in [TRANSPORT_MODE, AES_TRANSPORT_MODE]]])

with patch("strawberry.core.media.rtp.extension.time.time", return_value=1700000000.123):
    for ext in [None, HeaderExtension(), HeaderExtension(rich=False),
                HeaderExtension(stream_type="screen", rid="éabcdefghijklmnopq", repaired=True),
                HeaderExtension(stream_type="", rid="é")]:
        add(RtpHeader(100, bool(ext), 65535, 1234, 42, bool(ext)).pack(),
            (ext.build(65535) if ext else b"")+b"abc")
add(report[:8], report[8:])

# Three primary packets and one sender report have consumed counters 1..4.
ext = HeaderExtension()
ext.transport_sequence = 3
cache = RtxCache(2)
cache.record(3, CachedPacket(b"\x65abc", (6000).to_bytes(4, "big"), True))
rtx = []
conn = SimpleNamespace(
    secret_key=bytes(range(32)), nonce=4, _nonce_lock=Lock(), transport_mode=TRANSPORT_MODE,
    rtx_enabled=True, rtx_cache=cache, rtx_ssrc=43, video_extension=True,
    video_codec=SimpleNamespace(rtx_payload_type=101), video_sender=SimpleNamespace(extension=ext),
    send_packet=lambda data, media: rtx.append(data.hex()),
)
with patch("strawberry.core.media.rtp.extension.time.time", return_value=1700000000.123):
    assert BaseConnection.send_rtx(conn, 3)
Path(__file__).with_name("wire.json").write_text(json.dumps(dict(cases=cases, packets=packets, rtx=rtx), indent=2)+"\n")
