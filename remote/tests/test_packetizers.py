"""Packetizers and the RTP sender, without a connection.

`RtpSender.packets(frame)` is the whole send flow minus the socket, so every
wire invariant here is checked on plaintext packets. The independent receiver
in `support/rtp.py` proves the bytes decode; these tests pin the facts a
receiver keys off.
"""

from __future__ import annotations

import dataclasses
import struct
from functools import cache
from pathlib import Path

import pytest
from hypothesis import example, given, settings
from hypothesis import strategies as st
from strawberry_cord_testing.rtp import DEPACKETIZERS

from strawberry_remote.common.bitstream.ivf import IvfFrameIterator
from strawberry_remote.common.bitstream.leb128 import leb128
from strawberry_remote.core.media.codecs.specs import VIDEO_CODECS, video_codec
from strawberry_remote.core.media.feedback.constants import NTP_EPOCH_MS
from strawberry_remote.core.media.frames import AccessUnit, FrameData
from strawberry_remote.core.media.packetize import (
    PACKETIZERS,
    AV1Packetizer,
    VP9Packetizer,
    register_video_codec,
    video_packetizer,
)
from strawberry_remote.core.media.rtp import MTU, RtpHeader, SenderReports
from strawberry_remote.core.transport import base_connection
from tests.support.send import Sink, frame_of, make_audio_sender, make_sender

CODECS = ("H264", "H265", "VP8", "VP9", "AV1")
VP9_PACKETIZER = VP9Packetizer()
SAMPLE = Path(__file__).parent / "fixtures" / "av1_sample.ivf"


def body(codec: str, size: int):
    if codec in ("H264", "H265"):
        header = b"\x65" if codec == "H264" else b"\x26\x01"
        return frame_of(codec, header + b"\xaa" * size)
    if codec == "AV1":
        return frame_of(codec, b"\x32" + leb128(size) + b"\xbb" * size)
    return frame_of(codec, b"\x82\x49\x83\x42" + b"\x00" * size)


AEAD_FRAMING = 20
"""The 16 byte AEAD tag and 4 byte counter that follow every packet on the wire."""


def datagram_size(packet) -> int:
    """Bytes on the wire: header, extension, payload, then the AEAD framing."""
    return len(packet) + AEAD_FRAMING


PREAMBLE_BYTES = 4
TRANSPORT_CC_ELEMENT_ID = 5


def transport_sequence_of(extension: bytes) -> int:
    """The transport-wide sequence number, found by walking the one-byte
    header elements (RFC 5285), not by searching for a byte value."""
    position = PREAMBLE_BYTES
    while position < len(extension):
        header = extension[position]
        if header == 0:
            position += 1
            continue
        element_id, size = header >> 4, (header & 0x0F) + 1
        data = extension[position + 1 : position + 1 + size]
        if element_id == TRANSPORT_CC_ELEMENT_ID:
            return struct.unpack(">H", data)[0]
        position += 1 + size
    raise AssertionError("no transport-cc element in the extension")


@pytest.mark.parametrize("codec", CODECS)
class TestEveryCodec:
    @given(sizes=st.lists(st.integers(1, 12_000), min_size=1, max_size=3))
    @example(sizes=[400_000])
    @settings(max_examples=25)
    def test_a_frame_stream_has_consistent_headers_and_fits_the_mtu(self, codec, sizes):
        sender = make_sender(codec)
        frames = [sender.packets(body(codec, size)) for size in sizes]
        packets = [p for frame in frames for p in frame]

        for frame in frames:
            markers = [p.header.marker for p in frame]
            assert markers == [False] * (len(frame) - 1) + [True]
        assert [p.header.sequence for p in packets] == list(range(1, len(packets) + 1))
        assert [transport_sequence_of(p.extension) for p in packets] == list(
            range(len(packets))
        ), "transport-cc counts packets, not frames"
        assert all(datagram_size(p) <= MTU for p in packets)

    def test_a_large_frame_fills_its_packets_and_marks_only_the_last(self, codec):
        packets = make_sender(codec).packets(body(codec, 40_000))
        assert max(datagram_size(p) for p in packets) > MTU - 100
        assert [p.header.marker for p in packets] == [False] * (len(packets) - 1) + [
            True
        ]

    def test_timestamp_advances_once_per_frame(self, codec):
        sender = make_sender(codec, fps=30)
        sink = Sink()
        for _ in range(3):
            sender.send(sink, body(codec, 4000))
        stamps = {RtpHeader.unpack(p).timestamp for p in sink.media}
        assert stamps == {0, 3000, 6000}

    @given(size=st.integers(1, 20_000))
    @example(size=1)
    @settings(max_examples=30)
    def test_round_trips_through_the_independent_receiver(self, codec, size):
        frame = body(codec, size)
        payloads = [p.payload for p in make_sender(codec).packets(frame)]
        original = frame.data if isinstance(frame, FrameData) else frame.to_annex_b()
        got = DEPACKETIZERS[codec](payloads)
        if codec == "AV1":
            assert got
        elif codec in ("VP8", "VP9"):
            assert got == original
        else:
            assert got.replace(b"\x00\x00\x00\x01", b"") == original.replace(
                b"\x00\x00\x00\x01", b""
            )

    def test_a_frame_of_the_wrong_kind_is_refused(self, codec):
        wrong = FrameData(b"x") if codec in ("H264", "H265") else AccessUnit((b"x",))
        with pytest.raises(TypeError):
            make_sender(codec).packets(wrong)


class TestH26x:
    def test_a_nal_that_fits_goes_whole_with_its_own_type(self):
        nalus = (
            b"\x46\x01\x0a",
            b"\x26\x01" + b"\xcc" * 60,
            b"\x02\x01" + b"\xdd" * 60,
        )
        payloads = [p.payload for p in make_sender("H265").packets(AccessUnit(nalus))]
        assert payloads == list(nalus)

    def test_h265_fu_keeps_layer_bits_and_changes_only_the_type(self):
        nalus = (b"\x46\x01\x0a", b"\x26\x01\x0a\x0b" + b"\xcc" * 4000)
        payloads = [p.payload for p in make_sender("H265").packets(AccessUnit(nalus))]
        fu = [p for p in payloads if (p[0] >> 1) & 0x3F == 49]
        assert fu[0][0] == (0x26 & 0x81) | (49 << 1)
        assert fu[0][1] == 0x01
        assert fu[0][2] & 0x3F == 19, "the FU header carries the original type"

    @pytest.mark.parametrize("codec", ["H264", "H265"])
    @given(extra=st.integers(1, 5000))
    @example(extra=1)
    @settings(max_examples=30)
    def test_fu_start_and_end_bits_are_on_different_packets(self, codec, extra):
        sender = make_sender(codec)
        header = b"\x65" if codec == "H264" else b"\x26\x01"
        frame = AccessUnit((header + b"\xcc" * (sender.payload_budget + extra),))
        offset = 1 if codec == "H264" else 2
        flags = [p.payload[offset] for p in sender.packets(frame)]
        assert flags[0] & 0x80 and not flags[0] & 0x40
        assert flags[-1] & 0x40 and not flags[-1] & 0x80
        assert all(not f & 0xC0 for f in flags[1:-1])


def picture_id(payload: bytes) -> int:
    return int.from_bytes(payload[2:4], "big") & 0x7FFF


VP9_RESOLUTION = b"\x10\x07\x80\x04\x38"
VP9_KEY = b"\x82\x49\x83\x42\x00" + b"\x11" * 40
VP9_DELTA = b"\x86\x49\x83\x42\x00" + b"\x11" * 40


class TestVpx:
    def test_vp8_descriptor_starts_on_the_first_packet_and_the_picture_id_steps_per_frame(
        self,
    ):
        sender = make_sender("VP8")
        first = [p.payload for p in sender.packets(body("VP8", 4000))]
        second = [p.payload for p in sender.packets(body("VP8", 100))]
        assert first[0][0] == 0x90 and all(p[0] == 0x80 for p in first[1:])
        assert {picture_id(p) for p in first} == {0}
        assert picture_id(second[0]) == 1

    def test_vp9_carries_resolution_on_every_packet_of_a_split_frame(self):
        sender = make_sender("VP9", resolution=(1920, 1080))
        payloads = [p.payload for p in sender.packets(body("VP9", 6000))]
        assert len(payloads) > 2
        assert all(p[0] & 0x02 and p[1:6] == VP9_RESOLUTION for p in payloads)
        assert payloads[0][0] & 0x08 and payloads[-1][0] & 0x04, "B on first, E on last"

    @pytest.mark.parametrize("frame", [VP9_KEY, VP9_DELTA], ids=["key", "delta"])
    def test_a_vp9_frame_reaches_the_wire_bare_behind_its_descriptor(self, frame):
        sender = make_sender("VP9", resolution=(1920, 1080))
        payload = sender.packets(FrameData(frame))[0].payload
        assert payload[0] & 0x02 and payload[1:6] == VP9_RESOLUTION
        assert payload[6:] == frame

    def test_vp9_frame_type_comes_from_the_plain_frame_not_the_ciphertext(self):
        sender = make_sender("VP9")
        key = sender.packets(FrameData(VP9_DELTA, plain=VP9_KEY))[0].payload[0]
        delta = sender.packets(FrameData(VP9_KEY, plain=VP9_DELTA))[0].payload[0]
        assert not key & 0x40, "a key frame is not inter-predicted"
        assert delta & 0x40, "a delta frame is"


@cache
def av1_units(count: int) -> tuple[bytes, ...]:
    with SAMPLE.open("rb") as stream:
        frames = IvfFrameIterator().iter_frames(stream.read(1 << 20))
        return tuple(unit for _, unit in zip(range(count), frames, strict=False))


class TestAv1:
    def test_real_temporal_units_packetize_cleanly(self):
        sender = make_sender("AV1")
        units = av1_units(40)
        assert len(units) == 40
        for unit in units:
            packets = sender.packets(FrameData(unit))
            assert packets
            assert [p.header.marker for p in packets].count(True) == 1
            first, *rest = (p.payload for p in packets)
            assert all(not p[0] & 0x08 for p in rest), "N only on the first packet"
            assert all(p[0] & 0x07 == 0 for p in (first, *rest)), "reserved bits clear"

    def test_key_frames_are_found_where_the_encoder_put_them(self):
        packetizer = AV1Packetizer()
        units = av1_units(125)
        assert len(units) > 120, "the fixture must reach its last key frame"
        keys = [i for i, u in enumerate(units) if packetizer.is_keyframe(FrameData(u))]
        assert keys == [0, 30, 60, 90, 120]

    def test_a_lone_temporal_delimiter_sends_nothing(self):
        assert make_sender("AV1").packets(FrameData(b"\x12\x00")) == []

    def test_the_encoder_asks_for_low_delay_prediction(self):
        params = VIDEO_CODECS["AV1"].quality.get("svtav1-params", "")
        assert "pred-struct=1" in params


class TestSenderReports:
    def reports(self, sink):
        return [p for p in sink.control if p[1] == 200]

    def test_one_well_formed_report_per_media_second(self):
        sender = make_sender("H265", ssrc=0xDEADBEEF)
        sink = Sink()
        sender.send(sink, frame_of("H265", bytes((19 << 1, 1)) + bytes(600_000)))
        (report,) = self.reports(sink)
        assert sink.control == [report], "reports are control traffic, not media"
        assert len(report) == 28
        version, pt, length, ssrc, msw, lsw, ts, packets, octets = struct.unpack(
            ">BBHIIIIII", report
        )
        assert (version >> 6, version & 0x3F, pt, length) == (2, 0, 200, 6)
        assert ssrc == 0xDEADBEEF and msw > 0 and ts == 0
        assert packets == len(sink.media) and octets > 0
        assert NTP_EPOCH_MS == -2_208_988_800_000

    def test_cadence_follows_the_media_clock_not_the_packet_count(self):
        sender = make_sender("H265")
        sink = Sink()
        small = frame_of("H265", bytes((1 << 1, 1)) + bytes(100))
        for _ in range(6):
            sender.send(sink, small)
        assert len(self.reports(sink)) == 1
        sender.stream.timestamp += 90000
        sender.send(sink, small)
        assert len(self.reports(sink)) == 2

    def test_clock_rate_sets_the_second(self):
        assert SenderReports(48000).due(0) and not SenderReports(48000).due(-1)


class TestAudio:
    def test_opus_is_one_packet_per_frame_with_no_marker(self):
        sender = make_audio_sender()
        sink = Sink()
        for _ in range(3):
            sender.send(sink, FrameData(b"\xfc" * 80))
        headers = [RtpHeader.unpack(p) for p in sink.media]
        assert [h.timestamp for h in headers] == [0, 960, 1920]
        assert not any(h.marker for h in headers)
        assert all(h.extension is False for h in headers)


class TestBudget:
    def test_the_extension_is_part_of_the_budget_exactly(self):
        with_extension = make_sender("H264")
        without = make_sender("H264", extension=False)
        assert (
            without.payload_budget - with_extension.payload_budget
            == with_extension.extension.size
        )


class TestRegistries:
    def test_a_codec_registered_at_runtime_can_be_sent(self):
        extra = dataclasses.replace(VIDEO_CODECS["VP8"], name="VP8X", payload_type=119)
        try:
            register_video_codec(extra, lambda codec: video_packetizer("VP8"), "vp8-x")
            assert video_codec("vp8-x") is extra
            assert type(video_packetizer("VP8X")).__name__ == "VP8Packetizer"
        finally:
            VIDEO_CODECS.pop("VP8X", None)
            PACKETIZERS.pop("VP8X", None)

    def test_a_registered_cipher_is_negotiated_in_preference_order(self, monkeypatch):
        mode = base_connection.ENCRYPTION_MODES[base_connection.TRANSPORT_MODE]
        monkeypatch.setattr(
            base_connection, "ENCRYPTION_MODES", dict(base_connection.ENCRYPTION_MODES)
        )
        monkeypatch.setattr(
            base_connection, "SUPPORTED_MODES", list(base_connection.SUPPORTED_MODES)
        )
        base_connection.register_cipher("aead_test_rtpsize", mode, preferred=True)
        usable = base_connection.usable_modes(
            [base_connection.TRANSPORT_MODE, "aead_test_rtpsize"]
        )
        assert usable[0] == "aead_test_rtpsize"


class TestFragmentationHeaders:
    """The exact bytes of an FU-A (RFC 6184) and an H.265 FU (RFC 7798)."""

    BUDGET = 40

    @pytest.mark.parametrize("nal_type", [1, 2, 5, 6, 7])
    def test_h264_fu_a_marks_start_and_end_and_keeps_nri_and_type(self, nal_type):
        nalu = bytes((0x60 | nal_type,)) + bytes(range(1, 100))  # NRI 3
        payloads = video_packetizer("H264").fragment(nalu, self.BUDGET)
        assert len(payloads) >= 3
        assert all(p[0] == 0x60 | 28 for p in payloads), "indicator: F/NRI + FU-A"
        assert [p[1] & 0xE0 for p in payloads] == [
            0x80,
            *[0x00] * (len(payloads) - 2),
            0x40,
        ], "S on the first, E on the last, reserved bit clear"
        assert all(p[1] & 0x1F == nal_type for p in payloads)
        assert all(len(p) == self.BUDGET for p in payloads[:-1])
        assert b"".join(p[2:] for p in payloads) == nalu[1:]

    @pytest.mark.parametrize("nal_type", [1, 2, 19, 20, 32, 34])
    def test_h265_fu_keeps_layer_and_tid_and_marks_start_and_end(self, nal_type):
        header = bytes((nal_type << 1 | 0x01, 0x0A))  # layer id msb 1, tid 3
        nalu = header + bytes(range(100))
        payloads = video_packetizer("H265").fragment(nalu, self.BUDGET)
        assert len(payloads) >= 3
        assert all(p[:2] == bytes((49 << 1 | 0x01, 0x0A)) for p in payloads)
        assert [p[2] & 0xC0 for p in payloads] == [
            0x80,
            *[0x00] * (len(payloads) - 2),
            0x40,
        ]
        assert all(p[2] & 0x3F == nal_type for p in payloads)
        assert all(len(p) == self.BUDGET for p in payloads[:-1])
        assert b"".join(p[3:] for p in payloads) == nalu[2:]


class TestVp9FrameType:
    """frame_type in the uncompressed header (VP9 bitstream spec, 6.2): marker 2
    bits, profile low, profile high, [reserved for profile 3], show_existing_frame,
    frame_type (0 = key frame)."""

    @staticmethod
    def header(profile: int, *, inter: bool) -> bytes:
        low, high = profile & 1, profile >> 1
        bits = [1, 0, low, high] + ([0] if profile == 3 else []) + [0, int(inter)]
        bits += [0] * (16 - len(bits))
        value = int("".join(map(str, bits)), 2)
        return value.to_bytes(2, "big")

    @pytest.mark.parametrize("profile", [0, 1, 2])
    @pytest.mark.parametrize("inter", [False, True], ids=["key", "inter"])
    def test_profiles_without_the_reserved_bit(self, profile, inter):
        frame = self.header(profile, inter=inter)
        assert VP9_PACKETIZER.is_inter_frame(frame) is inter

    @pytest.mark.parametrize("inter", [False, True], ids=["key", "inter"])
    def test_profile_3_has_a_reserved_bit_first(self, inter):
        assert VP9_PACKETIZER.is_inter_frame(self.header(3, inter=inter)) is inter
