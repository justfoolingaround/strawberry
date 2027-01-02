"""The shared media clock: what makes audio and video stay together.

Each track used to sleep one interval after every frame, against a counter of
frames sent. Nothing tied that to *when in the media* a frame belongs, so a
stall in one track, or a source with uneven frame spacing, moved the streams
relative to each other and the RTP timestamps (also counted) said so too.
These tests pin the replacement: schedule and RTP time both derive from the
frame's presentation time, on one clock.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable

import pytest
from hypothesis import given
from hypothesis import strategies as st

from strawberry_remote.core.media.frames import FrameData, Media, Timed
from strawberry_remote.core.media.packetize.opus import OpusPacketizer
from strawberry_remote.core.media.rtp.sender import RtpSender
from strawberry_remote.core.playback import (
    MediaGate,
    MediaSink,
    PlaybackControls,
    Timeline,
    Track,
)

# Wall-clock slack when a frame is released, in real seconds.
WALL_TOLERANCE = 0.03


class _Source:
    def __init__(self, items: list[Timed[object]]) -> None:
        self.items = items

    def reader(self, media: str) -> tuple[object, object]:
        return self, self

    def release(self, current: object) -> None:
        pass

    def iter_timed(self):
        yield from self.items


class _Recorder(MediaSink[object]):
    """Notes when (wall clock) and which presentation time each frame was sent."""

    def __init__(self, media: Media, controls: PlaybackControls, limit: int) -> None:
        super().__init__(None)
        self.media = media
        self.sent: list[tuple[float, float]] = []
        self.runs: list[float] = []
        self._controls = controls
        self._limit = limit

    def begin_run(self, run_start: float) -> None:
        self.runs.append(run_start)

    def send(self, payload: object, pts: float) -> None:
        self.sent.append((time.perf_counter(), pts))
        if len(self.sent) >= self._limit:
            self._controls.stop()


def _play(tracks_items: dict[Media, list[Timed[object]]]) -> dict[Media, _Recorder]:
    timeline = Timeline()
    controls = PlaybackControls(timeline)
    gate = MediaGate(len(tracks_items), on_release=timeline.begin_run)
    sinks = {
        media: _Recorder(media, controls, len(items))
        for media, items in tracks_items.items()
    }
    threads = [
        Track(
            _Source(items),
            sinks[media],
            timeline,
            controls,
            interval=0.02,
            gate=gate,
        ).spawn()
        for media, items in tracks_items.items()
    ]
    for thread in threads:
        thread.join(timeout=10)
    controls.stop()
    return sinks


@pytest.mark.parametrize(
    "times",
    [
        pytest.param([10.0 + i * 0.02 for i in range(25)], id="even"),
        pytest.param([0.0, 0.02, 0.10, 0.12, 0.30, 0.32], id="variable-frame-rate"),
    ],
)
def test_frames_are_released_at_their_presentation_time(
    fast_time: float, times: list[float]
):
    """Uneven spacing is kept: counting intervals would flatten it."""
    sinks = _play({"video": [Timed(t, b"x") for t in times]})
    sent = sinks["video"].sent
    start = sent[0][0]
    first = times[0]
    for (wall, pts), expected in zip(sent, times, strict=True):
        assert pts == pytest.approx(expected - first)
        assert abs((wall - start) * fast_time - (expected - first)) < (
            WALL_TOLERANCE * fast_time
        )


def test_streams_stay_aligned_by_their_timestamps(fast_time: float):
    """Audio that begins 0.2 s into the media is sent 0.2 s after video."""
    video = [Timed(i * 0.04, b"v") for i in range(10)]
    audio = [Timed(0.2 + i * 0.02, b"a") for i in range(10)]
    sinks = _play({"video": video, "audio": audio})
    gap = (sinks["audio"].sent[0][0] - sinks["video"].sent[0][0]) * fast_time
    assert abs(gap - 0.2) < 0.04 * fast_time, gap
    assert sinks["video"].runs == sinks["audio"].runs


def test_a_stall_moves_both_streams_together():
    """One track falling far behind slips the shared clock, not just itself."""
    timeline = Timeline()
    timeline.begin_run()
    before = timeline.due(0.0)
    generation = timeline.generation
    assert timeline.slip(0.7, generation)
    assert timeline.due(0.0) - before == pytest.approx(0.7)
    assert not timeline.slip(0.7, generation), "a slip is applied once per generation"
    assert timeline.due(0.0) - before == pytest.approx(0.7)


def test_pause_holds_the_clock_once_for_everyone():
    timeline = Timeline()
    controls = PlaybackControls(timeline)
    t0 = timeline.now()
    controls.pause()
    controls.pause()
    time.sleep(0.1)
    assert timeline.now() - t0 < 0.05
    assert controls.is_paused()
    controls.resume()
    controls.resume()
    time.sleep(0.05)
    assert 0.04 < timeline.now() - t0 < 0.15
    assert controls.is_playing()


class _Sink:
    dump_rtp = False

    def encrypt_data(self, header: bytes, payload: bytes) -> bytes:
        return header + payload

    def send_packet(self, packet: bytes, media: object = None) -> None:
        pass

    def note_rtp_packet(self, media: object, size: int, ssrc: int = 0, seq: int = 0):
        pass


def _sender(clock_rate: int = 48000, *, ssrc: int = 1234) -> RtpSender:
    sender = RtpSender(OpusPacketizer(), payload_type=120, ssrc=ssrc)
    sender.stream.clock_rate = clock_rate
    return sender


@given(
    start=st.floats(0.0, 1e5),
    pts=st.lists(st.floats(0.0, 3600.0), min_size=1, max_size=5),
    clock_rate=st.sampled_from([48000, 90000]),
)
def test_rtp_timestamp_comes_from_the_frames_time(
    start: float, pts: list[float], clock_rate: int
):
    sender = _sender(clock_rate)
    sender.bind_clock(lambda: start)
    sender.begin_run(start)
    sink = _Sink()
    base = sender.ticks_at(0.0)
    for at in pts:
        sender.send(sink, FrameData(b"\x01" * 10), at)
        assert sender.timestamp == (base + round(at * clock_rate)) % 2**32


def test_without_a_run_the_timestamp_still_counts_frames():
    sender = _sender()
    sink = _Sink()
    sender.send(sink, FrameData(b"\x01" * 10))
    first = sender.timestamp
    sender.send(sink, FrameData(b"\x01" * 10))
    assert sender.timestamp == first + 960


def test_both_streams_report_the_same_clock_at_the_same_instant():
    """What lets a receiver line audio up with video: one clock, two clock rates."""
    audio, video = _sender(48000), _sender(90000, ssrc=5678)
    clock = [100.0]
    for sender in (audio, video):
        sender.bind_clock(lambda: clock[0])
        sender.begin_run(100.0)
    clock[0] = 102.5
    assert audio.ticks_now() - audio.ticks_at(0.0) == round(2.5 * 48000)
    assert video.ticks_now() - video.ticks_at(0.0) == round(2.5 * 90000)


def test_the_timeline_says_when_frames_start_and_stop():
    timeline = Timeline()
    seen: list[bool] = []
    stop = timeline.watch_started(lambda: seen.append(timeline.started))
    timeline.begin_run()
    timeline.expect(5.0)
    assert seen == [True, False]
    stop()
    timeline.begin_run()
    assert seen == [True, False]


class _Broken:
    """A source whose reader fails every time it is read, like a file that
    went bad part-way (the source raises rather than ending quietly)."""

    seekable = True

    def __init__(self, good_first: int = 0, *, resumes: bool = False) -> None:
        self.opened = 0
        self.good_first = good_first
        # each reopening picks up where the last got to, as a seekable file does;
        # otherwise it plays the same stretch from the start again
        self.resumes = resumes

    def reader(self, media: str) -> tuple[object, object]:
        self.opened += 1
        return self, self

    def release(self, current: object) -> None:
        pass

    def iter_timed(self):
        if self.opened <= self.good_first:
            start = (self.opened - 1) * 0.04 if self.resumes else 0.0
            yield from [Timed(start + i * 0.001, b"x") for i in range(40)]
        raise RuntimeError("the pipeline broke")


def _track(source, controls: PlaybackControls) -> Track[object]:
    sink = _Recorder("video", controls, limit=10_000)
    return Track(source, sink, Timeline(), controls, interval=0.01)


def test_a_source_that_keeps_failing_is_given_up_on(monkeypatch):
    """The bug this catches: a source that raised was retried every 3 s forever,
    and the player showed it as playing."""
    from strawberry_remote.core.playback import track as track_module

    monkeypatch.setattr(track_module, "RESTART_DELAY", 0.01)
    controls = PlaybackControls(Timeline())
    controls.repeat = False
    controls.expect_tracks(1)
    ended: list[str | None] = []
    controls.when_finished(lambda: ended.append(controls.failure))
    source = _Broken()
    thread = _track(source, controls).spawn()
    deadline = time.monotonic() + 5
    while not ended and time.monotonic() < deadline:
        time.sleep(0.01)
    controls.stop()
    thread.join(timeout=5)
    assert ended and ended[0] is not None and "failed 5 times" in ended[0]
    assert source.opened == 5, "no more tries after giving up"
    controls.restart()
    assert controls.failure is None, "the next source starts clean"


def test_a_repeating_source_or_one_that_recovers_is_not_given_up_on(monkeypatch):
    from strawberry_remote.core.playback import track as track_module

    monkeypatch.setattr(track_module, "RESTART_DELAY", 0.01)
    # Recovered: the 40 frames of a good read (0.039 s) count as sustained here.
    monkeypatch.setattr(track_module, "RECOVERED_SECONDS", 0.03)
    recovering = _Broken(good_first=20, resumes=True)
    for repeat, source in ((True, _Broken()), (False, recovering)):
        controls = PlaybackControls(Timeline())
        controls.repeat = repeat
        controls.expect_tracks(1)
        thread = _track(source, controls).spawn()
        deadline = time.monotonic() + 10
        while source.opened < 8 and time.monotonic() < deadline:
            time.sleep(0.01)
        assert source.opened >= 8 and not controls.finished, (repeat, source.opened)
        controls.stop()
        thread.join(timeout=5)


def test_a_source_that_plays_a_little_then_fails_each_time_is_given_up_on(
    monkeypatch,
):
    """The bug this catches: 30 frames (0.6 s of sound) counted as recovered, so
    a corrupt stretch that played a moment and failed was retried for ever."""
    from strawberry_remote.core.playback import track as track_module

    monkeypatch.setattr(track_module, "RESTART_DELAY", 0.01)
    source = _Broken(good_first=1_000)
    controls = PlaybackControls(Timeline())
    controls.repeat = False
    controls.expect_tracks(1)
    thread = _track(source, controls).spawn()
    deadline = time.monotonic() + 10
    while not controls.finished and time.monotonic() < deadline:
        time.sleep(0.01)
    controls.stop()
    thread.join(timeout=5)
    assert controls.finished and controls.failure is not None
    assert source.opened == 5


def test_a_source_that_fails_at_the_same_place_each_time_is_given_up_on(
    monkeypatch,
):
    """The bug this catches: each reopening replayed the same stretch from the
    start, long enough to count as recovered, then failed at the same place;
    so it was retried for ever."""
    from strawberry_remote.core.playback import track as track_module

    monkeypatch.setattr(track_module, "RESTART_DELAY", 0.01)
    monkeypatch.setattr(track_module, "RECOVERED_SECONDS", 0.03)
    source = _Broken(good_first=1_000)
    controls = PlaybackControls(Timeline())
    controls.repeat = False
    controls.expect_tracks(1)
    thread = _track(source, controls).spawn()
    deadline = time.monotonic() + 10
    while not controls.finished and time.monotonic() < deadline:
        time.sleep(0.01)
    controls.stop()
    thread.join(timeout=5)
    assert controls.finished and controls.failure is not None
    assert source.opened == 5


class _Ending:
    """A live source that plays, then ends cleanly each time it is opened again:
    the broadcast is over."""

    seekable = False

    def __init__(self, fail_first: bool = False) -> None:
        self.opened = 0
        self.fail_first = fail_first

    def reader(self, media: str) -> tuple[object, object]:
        self.opened += 1
        return self, self

    def release(self, current: object) -> None:
        pass

    def iter_timed(self):
        if self.fail_first and self.opened == 1:
            raise RuntimeError("a hiccup, before it played")
        if self.opened == 1 + self.fail_first:
            yield from [Timed(i * 0.01, b"x") for i in range(3)]
        # Opened again after that: nothing, the broadcast is over.


@pytest.mark.parametrize("fail_first", [False, True], ids=["clean", "after-a-hiccup"])
def test_a_live_source_that_only_ever_ends_has_ended_not_failed(
    monkeypatch, fail_first: bool
):
    """The bug this catches: a broadcast that was over was reported as a source
    that failed five times. A failure it recovered from does not count."""
    from strawberry_remote.core.playback import track as track_module

    monkeypatch.setattr(track_module, "RESTART_DELAY", 0.01)
    monkeypatch.setattr(track_module, "RECOVERED_SECONDS", 0.001)
    source = _Ending(fail_first)
    controls = PlaybackControls(Timeline())
    controls.repeat = False
    controls.expect_tracks(1)
    thread = _track(source, controls).spawn()
    deadline = time.monotonic() + 10
    while not controls.finished and time.monotonic() < deadline:
        time.sleep(0.01)
    controls.stop()
    thread.join(timeout=5)
    assert controls.finished and controls.failure is None
    assert source.opened == 5 + fail_first


def test_failures_of_one_position_do_not_count_against_the_next(monkeypatch):
    """Four failures, a seek, then four more: each position had fewer than five."""
    from strawberry_remote.core.playback import track as track_module

    monkeypatch.setattr(track_module, "RESTART_DELAY", 0.05)
    source = _Broken()
    controls = PlaybackControls(Timeline())
    controls.repeat = False
    controls.expect_tracks(1)
    thread = _track(source, controls).spawn()
    deadline = time.monotonic() + 10
    while source.opened < 4 and time.monotonic() < deadline:
        time.sleep(0.005)
    controls.restart()
    while source.opened < 8 and time.monotonic() < deadline:
        time.sleep(0.005)
    failed_early = controls.failure
    controls.stop()
    thread.join(timeout=5)
    assert source.opened >= 8 and failed_early is None


class _LockThatLetsOneIn:
    """A lock that runs `hook` right after a release: another thread taking the
    lock in exactly that gap, made deterministic."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.hook: Callable[[], None] | None = None

    def __enter__(self) -> bool:
        return self._lock.acquire()

    def __exit__(self, *_: object) -> None:
        self._lock.release()
        hook, self.hook = self.hook, None
        if hook is not None:
            hook()


def test_a_finish_callback_added_as_the_last_track_ends_is_still_called(monkeypatch):
    """The bug this catches: the finished event was set after the lock was let
    go, so a callback added in that gap was queued and never called, and the
    queue waited forever on an item that had ended."""
    controls = PlaybackControls(Timeline())
    lock = _LockThatLetsOneIn()
    monkeypatch.setattr(controls, "_lock", lock)
    controls.expect_tracks(1)
    called: list[str] = []
    lock.hook = lambda: controls.when_finished(lambda: called.append("late"))
    assert controls.track_finished(controls.epoch)
    assert called == ["late"]


def test_a_track_that_ends_after_a_restart_counts_for_nothing():
    controls = PlaybackControls(Timeline())
    controls.expect_tracks(2)
    before = controls.epoch
    controls.restart()
    assert not controls.track_finished(before)
    assert controls.running == 2 and not controls.finished


def test_a_track_that_gives_up_ends_the_playback_without_waiting_for_the_other():
    """A live audio track would otherwise keep the failed item going forever."""
    controls = PlaybackControls(Timeline())
    controls.expect_tracks(2)
    called: list[str] = []
    controls.when_finished(lambda: called.append("ended"))
    epoch = controls.epoch
    assert controls.track_failed("broken", epoch)
    assert controls.finished and controls.failure == "broken" and called == ["ended"]
    assert not controls.track_finished(epoch), "the other track ends into nothing"
    assert called == ["ended"], "the callback runs once"


def test_a_pause_during_the_last_wait_before_a_frame_holds_that_frame(monkeypatch):
    """The bug this catches: pause was checked before the last short sleep but
    not after it, so a pause arriving then let one more frame out."""
    from strawberry_remote.core.playback import track as track_module

    timeline = Timeline()
    controls = PlaybackControls(timeline)
    recorder = _Recorder("video", controls, 2)
    resumed: list[float] = []
    real_sleep = time.sleep

    def resume() -> None:
        resumed.append(time.perf_counter())
        controls.resume()

    class _Clock:
        perf_counter = staticmethod(time.perf_counter)

        @staticmethod
        def sleep(seconds: float) -> None:
            if len(recorder.sent) == 1 and not resumed and not controls.paused:
                controls.pause()
                threading.Timer(0.2, resume).start()
            real_sleep(seconds)

    monkeypatch.setattr(track_module, "time", _Clock)
    items = [Timed(0.0, b"x"), Timed(0.01, b"y")]
    thread = Track(_Source(items), recorder, timeline, controls, interval=0.01).spawn()
    thread.join(timeout=10)
    controls.stop()
    assert len(recorder.sent) == 2 and resumed
    assert recorder.sent[1][0] >= resumed[0], "a frame went out while paused"
