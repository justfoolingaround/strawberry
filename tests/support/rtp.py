"""An RTP receiver written from the specs, not from the sender.

Everything here is deliberately independent of Straw Player's `straw-rtp`: it decrypts with libsodium and OpenSSL directly and
depacketizes with its own parsers. A receiver built from the sender's own
helpers can only ever agree with the sender - which is how a wrong nonce byte
order once survived against a tolerant peer. This one is the "other end".
"""

from __future__ import annotations

import struct
from dataclasses import dataclass, field

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from nacl.bindings import (
    crypto_aead_xchacha20poly1305_ietf_decrypt,
    crypto_aead_xchacha20poly1305_ietf_encrypt,
)


def _aes_encrypt(message: bytes, aad: bytes, nonce: bytes, key: bytes) -> bytes:
    """OpenSSL's AES: libsodium's refuses a CPU without AES instructions (a Pi 4)."""
    return AESGCM(key).encrypt(nonce, message, aad)


def _aes_decrypt(sealed: bytes, aad: bytes, nonce: bytes, key: bytes) -> bytes:
    return AESGCM(key).decrypt(nonce, sealed, aad)


CIPHERS = {
    "aead_xchacha20_poly1305_rtpsize": (
        crypto_aead_xchacha20poly1305_ietf_encrypt,
        crypto_aead_xchacha20poly1305_ietf_decrypt,
        24,
    ),
    "aead_aes256_gcm_rtpsize": (
        _aes_encrypt,
        _aes_decrypt,
        12,
    ),
}


def _nonce(mode: str, counter_bytes: bytes) -> bytes:
    return counter_bytes + b"\x00" * (CIPHERS[mode][2] - 4)


@dataclass
class RtpPacket:
    payload_type: int
    marker: bool
    sequence: int
    timestamp: int
    ssrc: int
    payload: bytes
    extension_profile: int | None
    extension_body: bytes
    counter: int
    size: int


def decrypt_rtp_packet(datagram: bytes, key: bytes, mode: str) -> RtpPacket:
    """Authenticate and decrypt one `aead_*_rtpsize` RTP datagram."""
    first = datagram[0]
    if first >> 6 != 2:
        raise ValueError("not RTP version 2")
    header_len = 12 + 4 * (first & 0x0F)
    has_extension = bool(first & 0x10)
    if has_extension:
        header_len += 4
    aad = datagram[:header_len]
    ciphertext, counter = datagram[header_len:-4], datagram[-4:]
    plain = CIPHERS[mode][1](ciphertext, aad, _nonce(mode, counter), key)

    extension_body, profile = b"", None
    if has_extension:
        profile = int.from_bytes(aad[-4:-2], "big")
        words = int.from_bytes(aad[-2:], "big")
        extension_body, plain = plain[: 4 * words], plain[4 * words :]
    return RtpPacket(
        payload_type=datagram[1] & 0x7F,
        marker=bool(datagram[1] & 0x80),
        sequence=int.from_bytes(datagram[2:4], "big"),
        timestamp=int.from_bytes(datagram[4:8], "big"),
        ssrc=int.from_bytes(datagram[8:12], "big"),
        payload=plain,
        extension_profile=profile,
        extension_body=extension_body,
        counter=int.from_bytes(counter, "little"),
        size=len(datagram),
    )


def encrypt_rtcp_packet(
    header: bytes, body: bytes, key: bytes, mode: str, counter: int
) -> bytes:
    """Build an encrypted RTCP datagram, as the media server would send it.

    `header` is the 8 authenticated bytes (RTCP header + sender SSRC), `body`
    is everything after (media SSRC + FCI), which is ciphertext on the wire.
    """
    counter_bytes = counter.to_bytes(4, "little")
    sealed = CIPHERS[mode][0](body, header, _nonce(mode, counter_bytes), key)
    return header + sealed + counter_bytes


def rtcp_nack(sender_ssrc: int, media_ssrc: int, sequences: list[int]) -> bytes:
    """The plaintext of a generic NACK (RFC 4585), one FCI entry per sequence."""
    fci = b"".join(struct.pack(">HH", seq, 0) for seq in sequences)
    length_words = 2 + len(sequences)
    header = struct.pack(">BBH", 0x81, 205, length_words) + sender_ssrc.to_bytes(
        4, "big"
    )
    return header + media_ssrc.to_bytes(4, "big") + fci


def rtcp_pli(sender_ssrc: int, media_ssrc: int) -> bytes:
    header = struct.pack(">BBH", 0x81, 206, 2) + sender_ssrc.to_bytes(4, "big")
    return header + media_ssrc.to_bytes(4, "big")


START_CODE = b"\x00\x00\x00\x01"


def depacketize_h264(payloads: list[bytes]) -> bytes:
    nals: list[bytes] = []
    fragment: bytearray | None = None
    for payload in payloads:
        kind = payload[0] & 0x1F
        if kind == 28:
            indicator, fu = payload[0], payload[1]
            if fu & 0x80 or fragment is None:
                fragment = bytearray([(indicator & 0xE0) | (fu & 0x1F)])
            fragment += payload[2:]
            if fu & 0x40:
                nals.append(bytes(fragment))
                fragment = None
        elif kind == 24:
            pos = 1
            while pos < len(payload):
                size = int.from_bytes(payload[pos : pos + 2], "big")
                nals.append(payload[pos + 2 : pos + 2 + size])
                pos += 2 + size
        else:
            nals.append(payload)
    assert fragment is None, "frame ended inside a fragmented NAL"
    return b"".join(START_CODE + nal for nal in nals)


def depacketize_h265(payloads: list[bytes]) -> bytes:
    nals: list[bytes] = []
    fragment: bytearray | None = None
    for payload in payloads:
        kind = (payload[0] >> 1) & 0x3F
        if kind == 49:
            fu = payload[2]
            if fu & 0x80 or fragment is None:
                first = (payload[0] & 0x81) | ((fu & 0x3F) << 1)
                fragment = bytearray([first, payload[1]])
            fragment += payload[3:]
            if fu & 0x40:
                nals.append(bytes(fragment))
                fragment = None
        elif kind == 48:
            pos = 2
            while pos < len(payload):
                size = int.from_bytes(payload[pos : pos + 2], "big")
                nals.append(payload[pos + 2 : pos + 2 + size])
                pos += 2 + size
        else:
            nals.append(payload)
    assert fragment is None, "frame ended inside a fragmented NAL"
    return b"".join(START_CODE + nal for nal in nals)


def depacketize_vp8(payloads: list[bytes]) -> bytes:
    """RFC 7741 payload descriptor, then the partition data."""
    out = bytearray()
    for payload in payloads:
        pos = 1
        if payload[0] & 0x80:
            ext = payload[1]
            pos = 2
            if ext & 0x80:
                pos += 2 if payload[pos] & 0x80 else 1
            if ext & 0x40:
                pos += 1
            if ext & 0x30:
                pos += 1
        out += payload[pos:]
    return bytes(out)


def depacketize_vp9(payloads: list[bytes]) -> bytes:
    """RFC 9628 payload descriptor (non-flexible, one spatial layer)."""
    out = bytearray()
    for payload in payloads:
        flags = payload[0]
        pos = 1
        if flags & 0x80:
            pos += 2 if payload[pos] & 0x80 else 1
        if flags & 0x20:
            pos += 1 if flags & 0x10 else 2
        if flags & 0x02:
            ss = payload[pos]
            pos += 1
            if (ss >> 4) & 1:
                pos += 4 * ((ss >> 5) + 1)
            if (ss >> 3) & 1:
                groups = payload[pos]
                pos += 1
                for _ in range(groups):
                    pos += 1 + ((payload[pos] >> 2) & 3)
        out += payload[pos:]
    return bytes(out)


def _leb128(buf: bytes, pos: int) -> tuple[int, int]:
    value = shift = 0
    start = pos
    while True:
        byte = buf[pos]
        pos += 1
        value |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return value, pos - start
        shift += 7


def _leb128_encode(value: int) -> bytes:
    out = bytearray()
    while True:
        byte = value & 0x7F
        value >>= 7
        out.append(byte | (0x80 if value else 0))
        if not value:
            return bytes(out)


def _with_size_field(obu: bytes) -> bytes:
    """Give an OBU its `obu_size`: RTP carries OBUs without one, decoders
    and DAVE's transform both work on the low-overhead (sized) format."""
    header = obu[0]
    if header & 0x02:
        return obu
    head_len = 1 + ((header >> 2) & 1)
    payload = obu[head_len:]
    return (
        bytes([header | 0x02])
        + obu[1:head_len]
        + _leb128_encode(len(payload))
        + payload
    )


def depacketize_av1(payloads: list[bytes]) -> bytes:
    """The AV1 RTP aggregation header (the OBU elements), undone: the OBUs
    of the temporal unit, each with its size field restored."""
    obus: list[bytes] = []
    pending = bytearray()
    for payload in payloads:
        agg = payload[0]
        z, y, w = agg >> 7, (agg >> 6) & 1, (agg >> 4) & 3
        pos, elements = 1, []
        while pos < len(payload):
            if w and len(elements) == w - 1:
                elements.append(payload[pos:])
                break
            size, used = _leb128(payload, pos)
            pos += used
            elements.append(payload[pos : pos + size])
            pos += size
        if z and y and len(elements) == 1:
            pending += elements.pop()
            continue
        if z:
            pending += elements.pop(0)
            obus.append(bytes(pending))
            pending = bytearray()
        if y:
            pending = bytearray(elements.pop())
        obus.extend(elements)
    assert not pending, "temporal unit ended inside an OBU"
    return b"".join(_with_size_field(obu) for obu in obus[:-1]) + (
        obus[-1] if obus else b""
    )


DEPACKETIZERS = {
    "H264": depacketize_h264,
    "H265": depacketize_h265,
    "VP8": depacketize_vp8,
    "VP9": depacketize_vp9,
    "AV1": depacketize_av1,
}


@dataclass
class StreamStats:
    """What a receiver can know about one SSRC from the packets alone."""

    packets: int = 0
    bytes: int = 0
    first_sequence: int | None = None
    last_sequence: int | None = None
    gaps: int = 0
    reordered: int = 0
    last_timestamp: int | None = None
    timestamps_went_backwards: int = 0
    arrivals: list[float] = field(default_factory=list)
    sizes: list[int] = field(default_factory=list)

    def note(self, packet: RtpPacket, now: float) -> None:
        self.packets += 1
        self.bytes += packet.size
        self.arrivals.append(now)
        self.sizes.append(packet.size)
        if self.last_sequence is not None:
            step = (packet.sequence - self.last_sequence) & 0xFFFF
            if step == 0 or step > 0x8000:
                self.reordered += 1
            elif step > 1:
                self.gaps += step - 1
        if self.first_sequence is None:
            self.first_sequence = packet.sequence
        if (
            self.last_sequence is None
            or ((packet.sequence - self.last_sequence) & 0xFFFF) < 0x8000
        ):
            self.last_sequence = packet.sequence
        if self.last_timestamp is not None:
            if ((packet.timestamp - self.last_timestamp) & 0xFFFFFFFF) > 0x80000000:
                self.timestamps_went_backwards += 1
        self.last_timestamp = packet.timestamp
