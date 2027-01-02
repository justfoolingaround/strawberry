"""What "buffering" says: size text, the line, the amount wanted and the ETA."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from hypothesis import given
from hypothesis import strategies as st

from strawberry_remote.core.media.source import buffer as buffer_module
from strawberry_remote.core.media.source.buffer import FrameBuffer
from strawberry_remote.quality.buffering import Buffering, reading, size_text, starved
from strawberry_remote.quality.constants import RESUME_SECONDS

MIB = 1024 * 1024


@pytest.mark.parametrize(
    ("count", "text"),
    [
        (0, "0B"),
        (900, "900B"),
        (1536, "1.5KiB"),
        (2.4 * MIB, "2.4MiB"),
        (10 * MIB, "10MiB"),
        (3 * 1024**3, "3GiB"),
    ],
    ids=["zero", "bytes", "fractional-kib", "fractional-mib", "whole-mib", "whole-gib"],
)
def test_sizes_read_the_way_a_developer_writes_them(count: float, text: str):
    assert size_text(count) == text


@pytest.mark.parametrize(
    ("line", "text"),
    [
        (
            Buffering(have=round(2.4 * MIB), need=10 * MIB, eta=2.0),
            "2.4MiB/10MiB (for approx. 2 seconds)",
        ),
        (Buffering(have=100, need=1000, eta=None), "100B/1000B (stalled)"),
        (Buffering(have=1, need=2, eta=0.2), "1B/2B (for approx. 1 second)"),
    ],
    ids=["seconds", "stalled", "singular"],
)
def test_the_buffering_line(line: Buffering, text: str):
    assert line.text == text


@given(have=st.integers(0, 10**9), need=st.integers(0, 10**9))
def test_the_fraction_is_bounded_and_zero_when_nothing_is_wanted(have: int, need: int):
    fraction = Buffering(have=have, need=need, eta=0.0).fraction
    assert 0.0 <= fraction <= 1.0
    if need == 0:
        assert fraction == 0.0


def test_the_amount_wanted_follows_the_bitrate():
    low, high = reading(0, 1000.0, 1_000_000), reading(0, 1000.0, 8_000_000)
    assert high.need > low.need * 3
    assert abs(high.need - RESUME_SECONDS * (1_000_000 + 16_000)) < 8
    assert reading(high.need, 1000.0, 8_000_000).eta == 0.0
    assert reading(0, 0.0, 8_000_000).eta is None


@given(rate=st.floats(2.0, 1e8), have=st.integers(0, 5_000_000))
def test_eta_is_what_is_missing_over_the_rate(rate: float, have: int):
    line = reading(have, rate, 8_000_000)
    assert line.eta == pytest.approx(max(0, line.need - have) / rate)


def test_starved():
    assert starved(10.2, 10.0)
    assert not starved(14.0, 10.0)
    assert not starved(None, 10.0)


def test_the_buffer_counts_bytes_ahead_and_how_fast_they_arrive(monkeypatch):
    now = [100.0]
    monkeypatch.setattr(
        buffer_module, "time", SimpleNamespace(monotonic=lambda: now[0])
    )
    buf: FrameBuffer[object] = FrameBuffer(rate=30, ahead=10)
    assert buf.bytes_ahead == 0 and buf.fill_rate() == 0.0
    buf.put(0.0, b"a" * 100)
    buf.put(0.1, [b"b" * 50, b"c" * 25])
    assert buf.bytes_ahead == 175
    entry = buf.get()
    assert entry is not None and entry.size == 100
    assert buf.bytes_ahead == 75
    now[0] += 0.2
    buf.put(0.2, b"d" * 1000)
    assert buf.fill_rate() == pytest.approx((100 + 75 + 1000 - 100) / 0.2)
