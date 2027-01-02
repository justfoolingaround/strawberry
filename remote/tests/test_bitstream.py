"""The framing primitives under the packetizers: leb128 and IVF."""

from __future__ import annotations

import struct

import pytest
from hypothesis import given
from hypothesis import strategies as st
from strawberry_cord_testing.rtp import _leb128 as oracle_read
from strawberry_cord_testing.rtp import _leb128_encode as oracle_write

from strawberry_remote.common.bitstream.constants import IVF_FILE_HEADER_SIZE, IVF_MAGIC
from strawberry_remote.common.bitstream.fragment import split_for_fragments
from strawberry_remote.common.bitstream.ivf import IvfFrameIterator
from strawberry_remote.common.bitstream.leb128 import leb128, leb128_size, read_leb128

SIZES = st.integers(min_value=0, max_value=(1 << 56) - 1)


@given(SIZES)
def test_leb128_round_trips_and_sizes_itself(value):
    encoded = leb128(value)
    assert read_leb128(encoded + b"tail", 0) == (value, len(encoded))
    assert len(encoded) == leb128_size(value)
    assert encoded == oracle_write(value)
    assert oracle_read(encoded, 0) == (value, len(encoded))


@pytest.mark.parametrize(
    "data",
    [b"", b"\x80", b"\xff" * 8, b"\x80" * 9],
    ids=["empty", "cut-short", "eight-continuations", "too-long"],
)
def test_a_malformed_leb128_is_refused(data):
    with pytest.raises(ValueError, match=r"^malformed leb128$"):
        read_leb128(data, 0)


def test_a_leb128_is_at_most_eight_bytes_and_its_size_steps_at_128():
    assert read_leb128(b"\xff" * 7 + b"\x7f", 0) == ((1 << 56) - 1, 8)
    with pytest.raises(ValueError, match=r"^malformed leb128$"):
        read_leb128(b"\x80" * 8 + b"\x01", 0)
    assert [leb128_size(v) for v in (0, 127, 128, 129, 16383, 16384)] == [
        1,
        1,
        2,
        2,
        2,
        3,
    ]
    assert read_leb128(b"\x80\x01", 0) == (128, 2)
    assert read_leb128(b"x\xff\x01", 1) == (255, 2)


def ivf(frames: list[bytes], *, header_length: int = IVF_FILE_HEADER_SIZE) -> bytes:
    header = IVF_MAGIC + struct.pack("<HH", 0, header_length)
    header = header.ljust(header_length, b"\0")
    body = b"".join(
        struct.pack("<IQ", len(frame), index) + frame
        for index, frame in enumerate(frames)
    )
    return header + body


def feed(stream: bytes, cuts: list[int]) -> list[bytes]:
    reader = IvfFrameIterator()
    out: list[bytes] = []
    last = 0
    for cut in [*sorted(c % (len(stream) + 1) for c in cuts), len(stream)]:
        out.extend(reader.iter_frames(stream[last:cut]))
        last = cut
    return out


@given(
    st.lists(st.binary(max_size=40), max_size=6),
    st.lists(st.integers(min_value=0), max_size=8),
)
def test_frames_come_out_whole_however_the_stream_is_cut(frames, cuts):
    assert feed(ivf(frames), cuts) == frames


def test_a_file_header_longer_than_the_usual_is_skipped_whole():
    assert feed(ivf([b"abc"], header_length=48), []) == [b"abc"]


def test_a_stream_that_is_not_ivf_yields_nothing():
    assert feed(b"RIFF" + bytes(60), []) == []


def test_a_zero_header_length_means_the_standard_one():
    stream = ivf([b"abc"])
    assert feed(stream[:6] + b"\0\0" + stream[8:], []) == [b"abc"]


@given(st.binary(min_size=1, max_size=300), st.integers(min_value=-3, max_value=80))
def test_fragments_rejoin_fill_the_budget_and_are_never_one_piece(data, budget):
    pieces = split_for_fragments(data, budget)
    limit = max(1, budget)
    assert b"".join(pieces) == data
    if len(data) > limit:
        assert all(len(p) == limit for p in pieces[:-1])
        assert 0 < len(pieces[-1]) <= limit
    else:
        # a unit that already fits is still halved, so it has a start and an end
        assert [len(p) for p in pieces] == (
            [len(data)] if len(data) == 1 else [-(-len(data) // 2), len(data) // 2]
        )
