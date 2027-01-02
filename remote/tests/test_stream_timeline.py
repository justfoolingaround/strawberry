"""How far behind live a followed stream is: capture times, and the stream's seconds."""

from __future__ import annotations

import time
from collections.abc import Iterator
from datetime import UTC, datetime

import m3u8
import pytest

from strawberry_remote.ext.streamproxy.follow import next_segments
from strawberry_remote.ext.streamproxy.playlist import SegmentFilter
from strawberry_remote.ext.streamproxy.timeline import Timeline

BASE = "https://cdn.example/live/index.m3u8"
NOON = datetime(2026, 12, 20, 12, 0, 0, tzinfo=UTC).timestamp()

STAMPED = """#EXTM3U
#EXT-X-TARGETDURATION:2
#EXT-X-PROGRAM-DATE-TIME:2026-12-20T12:00:00.000Z
#EXTINF:2.000,
a.ts
#EXTINF:2.000,
b.ts
"""


class Ahead(SegmentFilter):
    def unwanted(self, playlist: m3u8.M3U8) -> frozenset[int]:
        return frozenset()

    def ahead(self, text: str) -> tuple[str, ...]:
        return ("p1.ts", "p2.ts")


def test_each_segment_carries_when_it_was_captured():
    look = next_segments(STAMPED, BASE, None, segments=None, edge=2)
    assert [(p.seconds, p.captured) for p in look.fresh] == [
        (2.0, NOON),
        (2.0, NOON + 2),
    ]


def test_announced_segments_continue_the_capture_times_after_the_last_one():
    look = next_segments(STAMPED, BASE, None, segments=Ahead(), edge=4)
    assert [p.captured for p in look.fresh] == [NOON, NOON + 2, NOON + 4, NOON + 6]


def test_without_a_date_nothing_is_known():
    plain = STAMPED.replace("#EXT-X-PROGRAM-DATE-TIME:2026-12-20T12:00:00.000Z\n", "")
    look = next_segments(plain, BASE, None, segments=Ahead(), edge=4)
    assert [p.captured for p in look.fresh] == [None] * 4


def test_a_moment_maps_into_the_segment_that_holds_it():
    timeline = Timeline()
    timeline.add(2.0, NOON)
    timeline.add(2.0, NOON + 10)
    assert timeline.captured_at(0.5) == NOON + 0.5
    assert timeline.captured_at(2.0) == NOON + 10, "a cut joins two far-apart moments"
    assert timeline.captured_at(3.5) == NOON + 11.5


def test_a_segment_that_never_went_out_is_taken_back():
    timeline = Timeline()
    timeline.add(2.0, NOON)
    timeline.add(2.0, NOON + 2)
    timeline.take_back(2.0)
    timeline.add(2.0, NOON + 4)
    assert timeline.captured_at(2.5) == NOON + 4.5


def test_before_anything_or_without_a_date_it_is_unknown():
    timeline = Timeline()
    assert timeline.captured_at(0.0) is None
    timeline.add(2.0, None)
    assert timeline.captured_at(1.0) is None


@pytest.fixture
def away_from_utc(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """This machine's clock set to a zone well away from UTC."""
    monkeypatch.setenv("TZ", "Asia/Kathmandu")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


@pytest.mark.usefixtures("away_from_utc")
def test_a_date_without_a_zone_is_read_as_utc_not_as_this_machines_time():
    bare = STAMPED.replace("12:00:00.000Z", "12:00:00.000")
    look = next_segments(bare, BASE, None, segments=None, edge=1)
    assert look.fresh[0].captured == NOON + 2
