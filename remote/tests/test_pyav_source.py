"""The PyAV source, for the codecs that already work end to end.

H264/H265 and VP8/VP9 are the ones with a working send path today, so they
are what this exercises. AV1 is deliberately not asserted on: the send path
for it is still being brought up, and a passing test here would say nothing
about whether a viewer sees a picture.

The framing is the thing that can silently corrupt a stream while every
other assertion still passes:

* H26x packets must already be Annex B, because `NalPacketIterator` parses
  start codes and a double prefix breaks every NAL
* VPx packets are bare frames: no container header rides along
"""

from __future__ import annotations

import time
from pathlib import Path

import pytest
from strawberry_cord_testing.media import make_clip

from strawberry_remote.core.media.codecs.specs import VIDEO_CODECS
from strawberry_remote.core.media.encode.video import codec_family
from strawberry_remote.core.media.source.load import EncodeLoad
from strawberry_remote.core.media.source.pyav_source import PyAVSource
from strawberry_remote.core.transport.base_connection import decrypt_rtp, encrypt_rtp

from .support.send import frame_of, make_sender

AV1_SAMPLE = Path(__file__).parent / "fixtures" / "av1_sample.ivf"
H26X = ["H264", "H265"]
VPX = ["VP8", "VP9"]


@pytest.fixture(scope="module")
def hd_clip(tmp_path_factory):
    """720p, so every size these tests ask for is a re-encode."""
    return make_clip(
        tmp_path_factory.mktemp("pyav") / "hd.mp4", seconds=2.0, width=1280, height=720
    )


@pytest.fixture(scope="module")
def full_hd_clip(tmp_path_factory):
    return make_clip(
        tmp_path_factory.mktemp("pyav_fhd") / "fhd.mp4",
        seconds=3.0,
        width=1920,
        height=1080,
    )


def _source(path, name: str, *, width: int = 320, height: int = 180, **options):
    return PyAVSource(
        str(path),
        codec=VIDEO_CODECS[name],
        width=width,
        height=height,
        framerate=options.pop("framerate", 30),
        **options,
    )


def take(source: PyAVSource, limit: int) -> list:
    frames = []
    for frame in source.iter_packets():
        frames.append(frame)
        if len(frames) >= limit:
            break
    return frames


@pytest.mark.parametrize(
    ("name", "family"),
    [
        ("libx264", "h264"),
        ("h264", "h264"),
        ("libx265", "hevc"),
        ("hevc", "hevc"),
        ("h265", "hevc"),
        ("libvpx", "vp8"),
        ("vp8", "vp8"),
        ("libvpx-vp9", "vp9"),
        ("vp9", "vp9"),
        ("libsvtav1", "av1"),
        ("libdav1d", "av1"),
        ("av1", "av1"),
    ],
)
def test_codec_families_collapse(name: str, family: str):
    """`libx264` is H.264; comparing raw names would never match."""
    assert codec_family(name) == family


@pytest.mark.parametrize(
    ("name", "required"),
    [
        pytest.param("H264", {"IDR": 5, "SPS": 7, "PPS": 8}, id="H264"),
        pytest.param("H265", {"IDR": 20, "VPS": 32, "SPS": 33, "PPS": 34}, id="H265"),
    ],
)
def test_h26x_packets_are_already_annex_b(hd_clip, name: str, required: dict):
    """The bug this catches: prepending a start code breaks every NAL.

    `NalPacketIterator` splits on start codes, so a doubled prefix yields
    an empty first unit and shifts every subsequent NAL type by one.
    """
    spec = VIDEO_CODECS[name].nal
    assert spec is not None
    with _source(hd_clip, name, bitrate=400_000) as source:
        assert source.reencoded, "expected a re-encode for a size change"
        frames = take(source, 20)
    assert len(frames) == 20
    assert all(isinstance(f, list) for f in frames), "access units, not blobs"
    nalus = [nalu for access_unit in frames for nalu in access_unit]
    assert all(nalus), "an empty NAL unit means a doubled start code"
    types = {spec.type(nalu) for nalu in nalus}
    for label, nal_type in required.items():
        assert nal_type in types, f"no {label} in {sorted(types)}"


@pytest.mark.parametrize("name", VPX)
def test_vpx_frames_are_bare_temporal_units(hd_clip, name: str):
    """VP8/VP9 frames go out as the frame, with no container header.

    They used to be wrapped in an IVF frame header, which put a 12 byte
    u32-size/u64-pts prefix in front of every RTP payload.
    """
    with _source(hd_clip, name, bitrate=400_000) as source:
        frames = take(source, 15)
    assert frames and all(frames), "an empty frame"
    assert all(f[:4] != b"DKIF" for f in frames), "an IVF header rides along"


@pytest.mark.parametrize(
    ("width", "height", "reencoded"),
    [(640, 360, False), (320, 180, True)],
    ids=["same-size-remuxes", "size-change-reencodes"],
)
def test_passthrough_when_codec_and_size_match(width, height, reencoded):
    """A source already in the codec we send must not be re-encoded."""
    with _source(
        AV1_SAMPLE, "AV1", width=width, height=height, bitrate=6_000_000
    ) as source:
        assert source.reencoded is reencoded
        assert (source.video_encoder is None) is (not reencoded), (
            "a remux must not hold an encoder"
        )


@pytest.mark.parametrize(("framerate", "frames"), [(15, 30), (30, 60)])
def test_frame_rate_is_held_by_dropping_frames(hd_clip, framerate, frames):
    """The point of in-process: we drop frames instead of lagging (2 s at 30)."""
    with _source(hd_clip, "H264", framerate=framerate, bitrate=400_000) as source:
        assert len(list(source.iter_packets())) == frames


def test_produces_frames_in_realtime(full_hd_clip):
    """The claim PyAV was adopted for."""
    with _source(
        full_hd_clip, "H264", width=1920, height=1080, bitrate=100_000
    ) as source:
        assert source.reencoded, "this must measure the encoder, not a remux"
        take(source, 10)
        started = time.perf_counter()
        frames = take(source, 60)
        elapsed = time.perf_counter() - started
    assert len(frames) >= 30, f"only {len(frames)} frames"
    rate = len(frames) / elapsed
    assert rate >= 15, f"{rate:.1f} fps is nowhere near realtime"


class _Wire:
    """The connection end of a sender: encrypts and keeps what it sends."""

    KEY = bytes(32)

    def __init__(self, name: str) -> None:
        self.video_codec = VIDEO_CODECS[name]
        self.video_extension = True
        self.dump_rtp = False
        self.video_resolution = (640, 360)
        self.out: list[bytes] = []

    def encrypt_data(self, header: bytes, payload: bytes) -> bytes:
        return encrypt_rtp(header, payload, self.KEY, 1)

    def send_packet(self, packet: bytes, media=None) -> None:
        if media is not None:
            self.out.append(packet)

    def note_rtp_packet(self, *args) -> None:
        pass


@pytest.mark.parametrize("name", H26X + VPX)
def test_reaches_the_packetizers_with_one_marker_per_frame(hd_clip, name: str):
    """The whole path: PyAV source -> the real framing parser -> the real
    packetizer -> real transport encryption.

    The assertion that matters is the marker count: one marker per encoded
    frame. Without the access unit delimiters the frames merge and the marker
    lands once at the end, which is a silent corruption - the stream still
    decodes, but frame boundaries are gone.
    """
    codec = VIDEO_CODECS[name]
    wire = _Wire(name)
    sender = make_sender(name, ssrc=9001, resolution=(640, 360))
    with _source(hd_clip, name, width=640, height=360, bitrate=1_500_000) as source:
        frames = take(source, 20)
    for chunk in frames:
        sender.send(
            wire, frame_of(name, *chunk) if codec.nal else frame_of(name, chunk)
        )
    assert wire.out, "no RTP packets"
    markers = sum(1 for p in wire.out if p[1] & 0x80)
    assert markers == len(frames), "the framing merged the frames"
    payload_type = decrypt_rtp(wire.out[0], _Wire.KEY)[0][1] & 0x7F
    assert payload_type == codec.payload_type
    assert max(len(p) for p in wire.out) <= 1200 + 64 + 20, "a packet over the MTU"


class _Held(EncodeLoad):
    """A load tracker that skips a fixed share and never adjusts it."""

    def __init__(self, fraction: float) -> None:
        super().__init__()
        self.fraction = fraction

    def record(self, busy: float, lasts: float) -> bool:
        return False


def test_a_live_source_that_is_behind_leaves_frames_out_and_a_file_does_not(hd_clip):
    def count(buffered: bool, fraction: float) -> int:
        with _source(hd_clip, "H264", bitrate=400_000, buffered=buffered) as source:
            if source._load is not None:
                source._load = _Held(fraction)
            return len(list(source.iter_packets()))

    whole = count(False, 0.0)
    assert 0.3 * whole < count(False, 0.5) < 0.7 * whole, "about half are left out"
    with _source(hd_clip, "H264", bitrate=400_000, buffered=True) as file:
        assert file._load is None, "a file is read ahead, so it is never thinned"
