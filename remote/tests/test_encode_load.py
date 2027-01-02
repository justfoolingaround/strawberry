"""Keeping up with a live source: how the frames to leave out are chosen."""

from __future__ import annotations

from itertools import pairwise

from strawberry_remote.core.media.source.constants import LOAD_MAX_SKIPPED
from strawberry_remote.core.media.source.load import EncodeLoad

FRAME = 1 / 60


def run(load: EncodeLoad, seconds: int, cost: float, rate: int = 60) -> list[int]:
    """Frames kept in each second, for frames that cost `cost` s to process."""
    kept = []
    for _ in range(seconds):
        count = 0
        for _ in range(rate):
            skip = load.skip()
            _ = load.record(0.0 if skip else cost, 1 / rate)
            count += not skip
        kept.append(count)
    return kept


def test_an_encoder_that_keeps_up_loses_no_frames():
    load = EncodeLoad()
    assert run(load, 5, cost=1 / 120) == [60] * 5
    assert load.fraction == 0.0


def test_a_slow_encoder_is_given_fewer_frames_until_it_keeps_up():
    load = EncodeLoad()
    kept = run(load, 8, cost=1 / 45)
    assert kept[-1] < 60, "frames are left out"
    assert kept[-1] > 30, "but not more than the encoder needs"
    assert load.load < 1.0, "the encoder is no longer behind"


def test_the_skipped_frames_are_spread_out_not_bunched():
    load = EncodeLoad()
    load.fraction = 0.25
    pattern = [load.skip() for _ in range(40)]
    gaps = [i for i, skipped in enumerate(pattern) if skipped]
    spacing = {b - a for a, b in pairwise(gaps)}
    assert spacing == {4}, "every fourth frame, never a run of dropped ones"


def test_frames_come_back_when_the_encoder_has_room_again():
    load = EncodeLoad()
    _ = run(load, 6, cost=1 / 45)
    assert load.fraction > 0
    _ = run(load, 20, cost=1 / 400)
    assert load.fraction == 0.0


def test_no_more_than_the_ceiling_is_ever_left_out():
    load = EncodeLoad()
    _ = run(load, 20, cost=1.0)
    assert load.fraction == LOAD_MAX_SKIPPED


def test_it_says_when_skipping_starts_and_stops_and_not_in_between():
    load = EncodeLoad()
    changes = []
    for _ in range(12):
        for _ in range(60):
            skip = load.skip()
            if load.record(0.0 if skip else 1 / 45, FRAME):
                changes.append(load.fraction > 0)
    assert changes == [True], "once, when it started"
    for _ in range(25):
        for _ in range(60):
            skip = load.skip()
            if load.record(0.0 if skip else 1 / 400, FRAME):
                changes.append(load.fraction > 0)
    assert changes == [True, False]


def test_a_burst_inside_one_window_does_not_change_anything():
    load = EncodeLoad()
    assert load.record(10.0, 0.5) is False
    assert load.fraction == 0.0


def test_a_share_that_does_not_divide_evenly_is_still_exact_over_time():
    load = EncodeLoad()
    load.fraction = 0.4
    assert sum(load.skip() for _ in range(100)) == 40
