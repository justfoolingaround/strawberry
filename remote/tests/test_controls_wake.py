"""Waiters on pause and restart are woken by the signal, not by a poll."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable

from strawberry_remote.core.playback.clock.controls import PlaybackControls
from strawberry_remote.core.playback.clock.timeline import Timeline

WAKE_BUDGET = 0.05
HOLD = 0.05


def _woken_after_signal(
    wait: Callable[[], object], signal: Callable[[], object]
) -> tuple[object, float]:
    """Run `wait` on a thread, fire `signal` once it is blocked, and return what
    it returned and how long after the signal it came back."""
    outcome: list[tuple[object, float]] = []
    thread = threading.Thread(
        target=lambda: outcome.append((wait(), time.perf_counter()))
    )
    thread.start()
    time.sleep(HOLD)
    assert thread.is_alive(), "the waiter returned before it was signalled"
    signalled = time.perf_counter()
    signal()
    thread.join(timeout=2)
    result, woke = outcome[0]
    return result, woke - signalled


def test_a_resume_wakes_a_paused_track_at_once():
    controls = PlaybackControls(Timeline())
    controls.pause()
    result, latency = _woken_after_signal(controls.wait_while_paused, controls.resume)
    assert result is True and latency < WAKE_BUDGET


def test_a_stop_wakes_a_paused_track_at_once():
    controls = PlaybackControls(Timeline())
    controls.pause()
    result, latency = _woken_after_signal(controls.wait_while_paused, controls.stop)
    assert result is False and latency < WAKE_BUDGET


def test_a_restart_wakes_a_finished_track_at_once():
    controls = PlaybackControls(Timeline())
    epoch = controls.epoch
    result, latency = _woken_after_signal(
        lambda: controls.idle_until_restart(epoch), controls.restart
    )
    assert result is True and latency < WAKE_BUDGET


def test_a_caller_owned_pause_event_is_still_noticed():
    external = threading.Event()
    external.set()
    controls = PlaybackControls(Timeline(), external_pause=external)
    assert controls.paused
    _, latency = _woken_after_signal(controls.wait_while_paused, external.clear)
    assert latency < 0.25
