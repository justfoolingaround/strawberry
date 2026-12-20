"""The shared media clock: what makes audio and video stay together.

Each track used to sleep one interval after every frame, against a counter of
frames sent. Nothing tied that to *when in the media* a frame belongs, so a
stall in one track, or a source with uneven frame spacing, moved the streams
relative to each other and the RTP timestamps (also counted) said so too.
These tests pin the replacement: schedule and RTP time both derive from the
frame's presentation time, on one clock.
"""

from __future__ import annotations

import time

import pytest
from hypothesis import given
from hypothesis import strategies as st

from strawberry.core.media.frames import FrameData, Media, Timed
from strawberry.core.media.packetize.opus import OpusPacketizer
from strawberry.core.media.rtp.sender import RtpSender
from strawberry.core.playback import (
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
