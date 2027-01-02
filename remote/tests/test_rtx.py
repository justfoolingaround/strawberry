"""RTX retransmission.

An earlier RTX attempt shipped, hit the wire, and had to be pulled: it
parsed RTCP straight off the socket and, because a Generic NACK's FCI is a
list of 16 bit sequence numbers, random ciphertext matched the sent-packet
window constantly. 10k junk packets turned into 6.1M injected datagrams,
which drowned the audio and the video.

The fix is structural rather than a tighter limit: feedback is decrypted
before it is parsed, so anything that does not authenticate is never acted
on. These tests pin that property down first, then the retransmission
itself.
"""

import struct
from types import SimpleNamespace

import pytest
from hypothesis import example, given, settings
from hypothesis import strategies as st
from nacl.exceptions import CryptoError

from strawberry_remote.core.media.codecs.specs import VIDEO_CODECS
from strawberry_remote.core.media.feedback.constants import (
    RTCP_RTPFB,
    RTX_CACHE_MAX_PACKETS,
    RTX_MAX_PER_NACK,
    RTX_MAX_PER_SECOND,
)
from strawberry_remote.core.media.feedback.rtcp import parse_rtcp_nack
from strawberry_remote.core.media.feedback.rtx import NackGate
from strawberry_remote.core.transport.base_connection import (
    BaseConnection,
    _aead_encrypt,
    decrypt_rtcp,
    decrypt_rtp,
    rtpsize_nonce,
)
from strawberry_remote.core.transport.stream_connection import UDPProtocol

KEY = bytes(range(32))
MODE = "aead_xchacha20_poly1305_rtpsize"
OUR_VIDEO_SSRC = 9001
OUR_RTX_SSRC = 9002
EXTENSION = bytes((0xBE, 0xDE, 0x00, 0x01, 0x51, 0x00, 0x00, 0x00))


def build_rtcp(
    pt: int, sender_ssrc: int, fci: bytes, media_ssrc: int = OUR_VIDEO_SSRC
) -> bytes:
    """A Generic NACK body: header, sender SSRC, media SSRC, FCI."""
    length_words = (12 + len(fci)) // 4 - 1
    header = bytes((0x80 | 1, pt)) + struct.pack(">H", length_words)
    return header + sender_ssrc.to_bytes(4, "big") + media_ssrc.to_bytes(4, "big") + fci


def nack_for(*sequences: int, media_ssrc: int = OUR_VIDEO_SSRC) -> bytes:
    fci = b"".join(struct.pack(">HH", seq, 0) for seq in sequences)
    return build_rtcp(RTCP_RTPFB, 555, fci, media_ssrc)


def encrypt_rtcp(body: bytes, counter: int = 1) -> bytes:
    """Encrypt an RTCP body with the 8 byte authenticated header.

    The trailing counter is little endian, as the reference writes it for both
    RTP and RTCP (samples/discord-native-voice src/transport/crypto.rs:
    `nonce_value.to_le_bytes()`), and as `encrypt_rtp` writes it here.
    """
    header = body[:8]
    ciphertext = _aead_encrypt(
        bytes(body[8:]), header, rtpsize_nonce(counter, MODE), KEY, MODE
    )
    return header + ciphertext + counter.to_bytes(4, "little")


@pytest.fixture
def conn() -> BaseConnection:
    conn = BaseConnection(video_codec="AV1")
    conn.secret_key = KEY
    conn.set_ssrc(4242, video_ssrc=OUR_VIDEO_SSRC, rtx_ssrc=OUR_RTX_SSRC)
    conn.video_sender.ssrc = OUR_VIDEO_SSRC
    conn.packets = []
    conn.send_packet = lambda packet, media=None: conn.packets.append(packet)
    return conn


def send_video(conn, seq: int, payload: bytes, marker: bool = False):
    header = bytes((0x90, VIDEO_CODECS["AV1"].payload_type | (0x80 if marker else 0)))
    header += struct.pack(">HII", seq, 90000, OUR_VIDEO_SSRC)
    return conn.encrypt_data(header, EXTENSION + payload)


def answer_nack(conn, datagram: bytes) -> int:
    """What the feedback path does: authenticate, parse, resend what is ours."""
    body = decrypt_rtcp(datagram, KEY, MODE)
    return sum(
        1
        for media_ssrc, seq in parse_rtcp_nack(body)
        if media_ssrc == conn.video_ssrc and conn.send_rtx(seq)
    )


nack_entries = st.lists(
    st.tuples(st.integers(0, 0xFFFF), st.integers(0, 0xFFFF)), min_size=1, max_size=8
)


@given(entries=nack_entries)
@example(entries=[(100, 0b11)])
@example(entries=[(0xFFFF, 0b1)])
@settings(max_examples=60)
def test_a_nack_names_each_pid_and_every_bit_of_its_mask(entries):
    fci = b"".join(struct.pack(">HH", pid, blp) for pid, blp in entries)
    wanted = [
        (OUR_VIDEO_SSRC, (pid + offset) & 0xFFFF)
        for pid, blp in entries
        for offset in [0, *(bit + 1 for bit in range(16) if blp >> bit & 1)]
    ]
    assert list(parse_rtcp_nack(build_rtcp(RTCP_RTPFB, 555, fci))) == wanted


def test_a_receiver_report_is_not_parsed_as_a_nack():
    assert list(parse_rtcp_nack(bytes((0x80 | 1, 201)) + bytes(20))) == []


@given(junk=st.binary(min_size=1, max_size=64))
@settings(max_examples=150)
def test_unauthenticated_bytes_never_become_feedback(junk):
    """The regression that broke the last attempt: forwarded media is
    ciphertext, and parsing it as RTCP made its 16 bit entries hit our window."""
    with pytest.raises((ValueError, CryptoError)):
        decrypt_rtcp(junk, KEY, MODE)


def test_any_single_flipped_byte_breaks_authentication():
    sealed = encrypt_rtcp(nack_for(8))
    for position in range(len(sealed)):
        tampered = bytearray(sealed)
        tampered[position] ^= 0xFF
        with pytest.raises((ValueError, CryptoError)):
            decrypt_rtcp(bytes(tampered), KEY, MODE)


@pytest.mark.parametrize("marker", [False, True], ids=["plain", "marker"])
def test_an_authenticated_nack_resends_a_faithful_rtx_packet(conn, marker):
    assert conn.rtx_enabled and conn.rtx_ssrc == OUR_RTX_SSRC
    send_video(conn, 10, b"A" * 200, marker=marker)
    send_video(conn, 11, b"B" * 200)

    assert answer_nack(conn, encrypt_rtcp(nack_for(10))) == 1
    assert len(conn.packets) == 1

    header, message = decrypt_rtp(conn.packets[0], KEY, MODE)
    assert header[1] & 0x7F == VIDEO_CODECS["AV1"].rtx_payload_type, "not sent as RTX"
    assert bool(header[1] & 0x80) is marker, "the marker bit was not preserved"
    assert int.from_bytes(header[4:8], "big") == 90000, "the timestamp was lost"
    assert int.from_bytes(header[8:12], "big") == OUR_RTX_SSRC, "wrong RTX ssrc"
    ext_words = int.from_bytes(header[14:16], "big")
    assert ext_words and message[: 4 * ext_words], "extension body was empty"
    after_extension = message[4 * ext_words :]
    assert int.from_bytes(after_extension[:2], "big") == 10, "wrong OSN"
    assert after_extension[2:] == b"A" * 200, "payload was not carried verbatim"


def test_a_nack_for_another_ssrc_is_ignored(conn):
    """A NACK naming another member's stream must not be answered."""
    send_video(conn, 5, b"D" * 100)
    assert answer_nack(conn, encrypt_rtcp(nack_for(5, media_ssrc=4242))) == 0
    assert not conn.packets


@pytest.mark.parametrize(
    "disable",
    [
        pytest.param(lambda conn: setattr(conn, "rtx_enabled", False), id="disabled"),
        pytest.param(lambda conn: setattr(conn, "rtx_ssrc", 0), id="no-rtx-ssrc"),
    ],
)
def test_nothing_is_resent_without_rtx_enabled_and_an_rtx_ssrc(conn, disable):
    disable(conn)
    send_video(conn, 3, b"E" * 40)
    assert not conn.send_rtx(3)
    assert not conn.packets


def test_rtx_packets_are_not_cached(conn):
    """A retransmission must not itself become retransmittable."""
    send_video(conn, 20, b"G" * 100)
    cached = len(conn.rtx_cache)
    assert conn.send_rtx(20)
    assert len(conn.rtx_cache) == cached, "RTX packet entered the cache"


def test_the_cache_is_bounded(conn):
    for seq in range(RTX_CACHE_MAX_PACKETS + 50):
        send_video(conn, seq, b"x" * 8)
    assert len(conn.rtx_cache) <= RTX_CACHE_MAX_PACKETS


def test_one_nack_cannot_ask_for_an_unbounded_flood():
    assert RTX_MAX_PER_NACK <= 1024, "the per-NACK cap is too high to matter"
    wanted = list(parse_rtcp_nack(nack_for(*range(1000, 1200))))
    assert len(wanted) > RTX_MAX_PER_NACK, "the NACK must name more than the cap"
    assert NackGate(RTX_MAX_PER_NACK, 10**9).allow(0.0, len(wanted)) == RTX_MAX_PER_NACK


def test_the_real_feedback_path_caps_one_nack_and_then_the_second(conn, monkeypatch):
    """`_resend_nacked` is what answers a viewer; the caps must hold there."""
    for seq in range(200):
        send_video(conn, seq, b"x" * 20)
    protocol = SimpleNamespace(conn=conn)
    monkeypatch.setattr(
        "strawberry_remote.core.transport.stream_connection.time.monotonic",
        lambda: 50.0,
    )

    UDPProtocol._resend_nacked(protocol, nack_for(*range(200)))
    assert len(conn.packets) == RTX_MAX_PER_NACK

    for _ in range(10):
        UDPProtocol._resend_nacked(protocol, nack_for(*range(200)))
    assert len(conn.packets) == RTX_MAX_PER_SECOND, "a second's worth, then no more"
