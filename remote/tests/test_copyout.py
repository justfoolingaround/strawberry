"""Hardware-decoded pictures that must be scaled: copied out of the decoder's
uncached memory once, then scaled, instead of decoding in software."""

from __future__ import annotations

import fractions
from pathlib import Path
from typing import cast

import av
import numpy as np
import pytest
from av import VideoFrame
from strawberry_cord_testing.media import make_clip

from strawberry_remote.core.media.accel import SOFTWARE, Acceleration
from strawberry_remote.core.media.accel.constants import CUVID_H264, V4L2_H264
from strawberry_remote.core.media.accel.copyout import copy_out
from strawberry_remote.core.media.source import pyav_source
from strawberry_remote.core.media.source.pyav_source import PyAVSource


class _Plane(bytearray):
    """A plane as a decoder leaves it: rows `line_size` apart, more rows than shown."""

    def __init__(self, rows: int, line_size: int, height: int) -> None:
        super().__init__(np.random.default_rng(rows).integers(0, 255, rows * line_size))
        self.line_size, self.height = line_size, height


class _Decoded:
    """A V4L2 picture: 1088 rows coded for 1080 shown, or padded rows."""

    def __init__(self, width: int, height: int, pad: int, extra_rows: int) -> None:
        self.width, self.height = width, height
        self.format = VideoFrame(width, height, "yuv420p").format
        sizes = [(width, height), (width // 2, height // 2), (width // 2, height // 2)]
        self.planes = [_Plane(h + extra_rows, w + pad, h) for w, h in sizes]
        self.pts, self.time_base = 42, fractions.Fraction(1, 60)
        self.color_range, self.colorspace = 1, 1


@pytest.mark.parametrize(("pad", "extra_rows"), [(0, 8), (64, 0), (32, 4)])
def test_a_copied_out_picture_is_the_one_decoded(pad: int, extra_rows: int) -> None:
    decoded = _Decoded(64, 48, pad, extra_rows)
    copied = copy_out(cast("VideoFrame", decoded))
    assert (copied.pts, copied.time_base) == (42, fractions.Fraction(1, 60))
    for plane, original in zip(copied.planes, decoded.planes, strict=True):
        shown = np.frombuffer(bytes(original), np.uint8).reshape(-1, original.line_size)
        got = np.frombuffer(plane, np.uint8).reshape(plane.height, plane.line_size)
        width = plane.width
        assert (got[:, :width] == shown[: plane.height, :width]).all()


@pytest.fixture(scope="module")
def big_clip(tmp_path_factory) -> Path:
    return make_clip(
        tmp_path_factory.mktemp("copy") / "big.mp4", seconds=2.0, audio=False
    )


def _as_hardware(monkeypatch, copies: list[int]) -> None:
    """The V4L2 decoder stood in for by the software one; every copy counted."""

    def software(stream, name):
        return stream.codec_context

    def counted(frame):
        copies.append(frame.pts)
        return copy_out(frame)

    monkeypatch.setattr(pyav_source, "open_video_decoder", software)
    monkeypatch.setattr(pyav_source, "copy_out", counted)


def _pictures(clip: Path, decoder: str) -> tuple[PyAVSource, list]:
    source = PyAVSource(
        str(clip),
        width=160,
        height=120,
        framerate=30,
        bitrate=400_000,
        buffered=True,
        accel=Acceleration(decoders=(("h264", decoder),)),
    )
    with source:
        items = list(source.video.iter_timed())
    return source, items


def test_a_scaled_v4l2_picture_is_copied_out_not_decoded_in_software(
    big_clip, monkeypatch
):
    """The bug this catches: scaling forced software decoding, 3 cores on a Pi
    for 1080p60 to 720p30 where hardware decoding and one copy take about half."""
    copies: list[int] = []
    _as_hardware(monkeypatch, copies)
    source, items = _pictures(big_clip, V4L2_H264)
    assert source.decoder_name == V4L2_H264
    assert len(copies) == len(items) == 60, "each picture sent copied once"
    monkeypatch.undo()
    plain, expected = _pictures(big_clip, SOFTWARE)
    assert plain.decoder_name == SOFTWARE
    decoder, reference = (
        av.CodecContext.create("h264", "r"),
        av.CodecContext.create("h264", "r"),
    )
    for item, want in zip(items, expected, strict=True):
        got = [f.to_ndarray() for f in decoder.decode(av.Packet(_joined(item.payload)))]
        ref = [
            f.to_ndarray() for f in reference.decode(av.Packet(_joined(want.payload)))
        ]
        assert len(got) == len(ref)
        for a, b in zip(got, ref, strict=True):
            assert np.abs(a.astype(int) - b.astype(int)).mean() < 2


def test_other_hardware_decoders_still_hand_scaling_to_software(big_clip, monkeypatch):
    copies: list[int] = []
    _as_hardware(monkeypatch, copies)
    source, _ = _pictures(big_clip, CUVID_H264)
    assert source.decoder_name == SOFTWARE and not copies


def _joined(payload) -> bytes:
    if isinstance(payload, list):
        return b"".join(b"\x00\x00\x00\x01" + nal for nal in payload)
    return payload
