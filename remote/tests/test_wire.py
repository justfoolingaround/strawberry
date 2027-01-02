"""What actually reaches the socket.

Every other packetizer test asserts on `send_frame` inputs or RTP headers.
That is not enough: the two worst bugs in this path (every datagram 56 bytes
over the MTU, and every frame going out as one burst) were invisible to those
tests and only showed up on the wire. So this drives the real pacer -
`StreamConnection.send_packet`, `call_soon_threadsafe`, `call_later` - and
measures the datagrams that are actually handed to the transport.
"""

import asyncio
import statistics
import time
from itertools import pairwise
from pathlib import Path

import pytest

from strawberry_remote.common.bitstream.leb128 import leb128
from strawberry_remote.core.media.codecs.specs import video_codec
from strawberry_remote.core.media.frames import AccessUnit, FrameData
from strawberry_remote.core.media.pace.pacer import Pacer
from strawberry_remote.core.media.source import PyAVSource
from strawberry_remote.core.transport.base_connection import encrypt_rtp
from strawberry_remote.core.transport.stream_connection import StreamConnection
from tests.support.send import make_sender

MTU = 1200
KEY = bytes(32)
TRANSPORT = "aead_xchacha20_poly1305_rtpsize"
ENCODE_PROBE = Path(__file__).parent / "fixtures" / "encode_probe.mp4"


class Encrypting:
    """Records datagrams the way the transport would see them."""

    dump_rtp = False

    def __init__(self, spec, resolution=(1920, 1080)):
        self.video_codec = spec
        self.video_resolution = resolution
        self.datagrams: list[bytes] = []
        self._counter = 0

    def encrypt_data(self, header, payload):
        self._counter += 1
        return encrypt_rtp(header, payload, KEY, self._counter, TRANSPORT)

    def send_packet(self, packet, media=None):
        if media is not None:
            self.datagrams.append(packet)

    def note_rtp_packet(self, *a):
        pass


def frame_for(codec: str, size: int):
    if codec in ("VP8", "VP9"):
        return FrameData(b"\x82\x49\x83\x42" + b"\x00" * size)
    if codec == "AV1":
        return FrameData(b"\x32" + leb128(size) + b"\xbb" * size)
    return AccessUnit((bytes((1,)) + b"\xaa" * size,))


@pytest.mark.parametrize("codec", ["H264", "H265", "VP8", "VP9", "AV1"])
def test_no_encrypted_datagram_exceeds_the_mtu_and_none_is_wasted(codec):
    """The MTU covers the whole datagram, for every codec and size.

    56 bytes of framing ride on every packet (12 RTP + 4 extension preamble +
    20 extension body + 16 AEAD tag + 4 rtpsize counter), so budgeting the
    *payload* at 1200 put every packet at 1256 and the path fragmented or
    dropped it - frames arrived with holes. The opposite failure is a budget
    so tight that packets are not filled.
    """
    for size in (100, 5_000, 40_000, 400_000):
        conn = Encrypting(video_codec(codec))
        make_sender(codec).send(conn, frame_for(codec, size))
        largest = max(len(d) for d in conn.datagrams)
        assert largest <= MTU, f"{codec} at {size}B: largest datagram is {largest}"
        if size >= 40_000:
            assert largest > MTU - 100, f"{codec} at {size}B: packets are not filled"


class Wire(StreamConnection):
    """StreamConnection with the network and the crypto stubbed out."""

    dump_rtp = False

    def __init__(self, spec, fps=30, bitrate=8_000_000):
        self.logger = type(
            "L", (), {"info": lambda *a, **k: None, "warning": lambda *a, **k: None}
        )()
        self.sent: list[tuple[float, int, bytes]] = []
        self.udp_transport = self
        self._closed = False
        self.video_codec = spec
        self.video_resolution = (1920, 1080)
        self.dave_manager = type(
            "D", (), {"ready": True, "encrypt_frame": lambda s, a, b, f: f}
        )()
        self.rtx_enabled = False
        self._counter = 0
        self.packet_size = 1200
        self.video_frame_interval = 1 / fps
        self.pacer = None
        self._fps = fps
        self._bitrate = bitrate

    def attach(self, loop):
        self.loop = loop
        self.pacer = Pacer(loop, self._send_datagram, resync=1 / self._fps)
        self.set_video_bitrate(self._bitrate)
        self.pacer.start()

    def is_closing(self):
        return False

    def sendto(self, packet):
        self.sent.append((time.perf_counter(), len(packet), packet))

    def get_extra_info(self, *a):
        return None

    def close(self):
        pass

    def note_rtp_packet(self, *a):
        pass

    def encrypt_data(self, header, payload):
        self._counter += 1
        return encrypt_rtp(header, payload, KEY, self._counter, TRANSPORT)

    def note_encoded_frame(self, media):
        pass

    def send_video_frame(self, chunks):
        self.video_sender.send(self, chunks)

    def send_audio_frame(self, frame):
        pass

    def maybe_report(self):
        pass

    def note_rtcp_feedback(self, *a, **k):
        pass


async def paced(conn, frames, seconds):
    conn.attach(asyncio.get_running_loop())
    conn.video_sender = make_sender("H264", fps=30)
    frame = frame_for("H264", 8_000_000 // 30 // 8)
    t0 = time.perf_counter()
    for _ in range(frames):
        conn.send_video_frame(frame)
    await asyncio.sleep(seconds)
    return t0


@pytest.mark.real_time
async def test_a_frame_is_not_delivered_as_one_burst_and_stays_within_the_mtu():
    """The inter-frame pacing, measured on the wire.

    The pacer's interval is ~1.6 ms at 8 Mbps, so one 1080p frame is ~34 KB =
    ~29 packets = ~47 ms of packets against a 33 ms frame interval. The
    pacer used to clamp its schedule to one frame interval ahead and then
    send every packet past that cap immediately, so most of each frame went
    out back to back. Past one frame interval behind, it must now resync and
    drop the stale schedule instead. The MTU must hold on this real path too.
    """
    conn = Wire(video_codec("H264"), fps=30, bitrate=8_000_000)
    t0 = await paced(conn, frames=30, seconds=1.0)
    times = [t - t0 for t, _, _ in conn.sent]
    assert len(times) > 100, f"only {len(times)} datagrams reached the wire"
    assert max(size for _, size, _ in conn.sent) <= MTU

    longest = run = 1
    for earlier, later in pairwise(times):
        run = run + 1 if later - earlier < 0.001 else 1
        longest = max(longest, run)
    frame_packets = len(times) / 30.0
    assert longest <= frame_packets * 1.5, (
        f"longest unpaced run is {longest} datagrams, but a frame is only "
        f"{frame_packets:.0f} packets - frames are still going out as bursts"
    )


@pytest.mark.real_time
async def test_pacer_resyncs_instead_of_queueing():
    """Behind schedule, the pacer drops the backlog rather than replaying it."""
    conn = Wire(video_codec("H264"), fps=30, bitrate=8_000_000)
    conn.attach(asyncio.get_running_loop())
    conn.video_sender = make_sender("H264")
    conn.pacer._next_at = conn.pacer.loop.time() - 5.0
    t0 = time.perf_counter()
    conn.send_video_frame(frame_for("H264", 40_000))
    await asyncio.sleep(0.2)
    assert conn.sent, "nothing was sent"
    first = conn.sent[0][0] - t0
    assert first < 0.05, (
        f"the first datagram went out {first * 1000:.0f} ms late; a stale "
        f"schedule should be dropped, not replayed"
    )
    assert conn.pacer.dropped >= 1, "the pacer did not count a resync"


def test_the_encode_is_not_collapsed():
    """The encoder must produce a real picture, not a starved one.

    `frame.pts = <frame index>` looked harmless - nothing downstream reads it,
    since the RTP clock belongs to the packetizer - but x264 reads the pts to
    work out a frame's duration, and a bare index is not a time. It budgeted
    every frame as though it were a whole keyframe interval and collapsed the
    encode from 9101 kbps to 1128 kbps. H264 now runs a constant-quality
    profile, so there is no bitrate target to reach - what has to hold is that
    the encode does not collapse.
    """
    target = 8_000_000
    source = PyAVSource(
        str(ENCODE_PROBE),
        codec=video_codec("H264"),
        width=1920,
        height=1080,
        framerate=30,
        bitrate=target,
        bitrate_max=int(target * 1.4),
    )
    try:
        sizes = []
        for unit in source.video.iter_packets():
            sizes.append(
                sum(len(x) for x in unit) if isinstance(unit, list) else len(unit)
            )
            if len(sizes) >= 40:
                break
    finally:
        source.close()

    assert sizes, "the encoder produced nothing"
    actual_kbps = statistics.mean(sizes) * 8 * 30 / 1000
    assert actual_kbps > 2_000, f"encoded at {actual_kbps:.0f} kbps: collapsed"
