"""The things that keep the stream real time and its logs readable: the frame
rate the encoder is asked for, the restart tally, lag reporting, and the DAVE
wait before media starts.

The lag is not a packetizer problem. A 60fps 1080p source asks libsvtav1
for more frames per second than this machine can encode (measured: ~15fps
via ffmpeg, ~22 in-process), so the encoder falls behind forever and the
pacer logs "lagging" on every frame. The rate is the source's own, and the
encoder preset has to be fast enough to sustain the common 30fps.

The restart tally matters because the sender retries forever: a source that
cannot be opened logs a traceback every few seconds, which buries everything
else. First few in full, then a periodic summary.
"""

from __future__ import annotations

import asyncio
import contextlib
import re
import time
from collections.abc import Callable, Iterator
from types import SimpleNamespace

import pytest
from hypothesis import example, given
from hypothesis import strategies as st

import strawberry_remote.core.transport.stream_connection as stream_connection
from strawberry_remote.common.logs import get_logger
from strawberry_remote.core.media.codecs.specs import VIDEO_CODECS
from strawberry_remote.core.media.encode.video import encoder_options
from strawberry_remote.core.media.source import Probe, ProbedVideo, VideoPlan
from strawberry_remote.core.playback import RestartTally
from strawberry_remote.core.playback import Timeline as MediaClock
from strawberry_remote.core.transport.stream_connection import StreamConnection

from .support.legacy_track import invoke_source_stream

# Frames per second libsvtav1 sustains at 1080p on the reference machine, by preset.
SVT_AV1_FPS_AT_1080P = {12: 30.4, 10: 21.0, 8: 14.5, 6: 7.0, 4: 4.2}
TYPICAL_SOURCE_FPS = 30


class _AsSource:
    """Wrap a packet-yielding object as a Source for the sender loop."""

    def __init__(self, reader) -> None:
        self._reader = reader

    def reader(self, media: str):
        return self, self._reader

    def release(self, source) -> None:
        pass


class _Packets:
    """A source of `count` packets, then (optionally) a failure; `before(i)` runs
    ahead of packet `i`, to simulate the source stalling."""

    def __init__(
        self,
        count: int,
        *,
        fail: bool = False,
        before: Callable[[int], None] = lambda i: None,
    ) -> None:
        self.count = count
        self.fail = fail
        self.before = before

    def iter_packets(self) -> Iterator[int]:
        for i in range(self.count):
            self.before(i)
            yield i
        if self.fail:
            raise RuntimeError("decoder went away")

    def close(self) -> None:
        pass


def _run_sender(source: _Packets, interval: float, *, stop_after: int) -> list[int]:
    """Run the sender loop on `source` until it has sent `stop_after` packets
    (the loop never returns by itself, so it is stopped with KeyboardInterrupt)."""
    sent: list[int] = []

    def send(_conn, packet: int) -> None:
        sent.append(packet)
        if len(sent) >= stop_after:
            raise KeyboardInterrupt

    with contextlib.suppress(KeyboardInterrupt):
        invoke_source_stream(
            _AsSource(source), None, "video", send, interval, None, MediaClock()
        )
    return sent


def stream_fps(source_fps: float) -> int:
    """The rate the streamer will actually encode at, through the real path:
    the probe is the only thing the plan looks at."""
    video = ProbedVideo(
        codec="h264",
        width=640,
        height=360,
        fps=source_fps,
        frame_rate="30/1",
        duration=None,
        bit_rate=None,
    )
    return VideoPlan.from_probe(Probe(video=(video,), audio=())).fps


@given(source_fps=st.floats(0.0, 500.0))
@example(source_fps=1750 / 29)
@example(source_fps=23.976)
@example(source_fps=0.4)
@example(source_fps=0.0)
def test_frame_rate_follows_the_source(source_fps: float):
    """The bug: the rate was clamped to [15, 30], overriding the source.

    The rate is not a label. It is the encoder's frame rate, the RTP
    timestamp step (90000/fps), the sender's interval, the rate announced in
    op 12 and the bitrate tier - and a 50fps source streamed as 30 had every
    one of those wrong. No ceiling, no floor; only that it stays usable.
    """
    assert stream_fps(source_fps) == max(1, round(source_fps))


def test_the_encoder_sustains_the_common_source_rate():
    """Passing the rate through only works if the encoder reaches it.

    With the preset this codec actually configured, a 1080p 30fps source - the
    common case - is sustained.
    """
    args = VIDEO_CODECS["AV1"].encoder_args
    preset = int(args[args.index("-preset") + 1])
    assert SVT_AV1_FPS_AT_1080P[preset] >= TYPICAL_SOURCE_FPS, (
        f"SVT-AV1 preset {preset} sustains only {SVT_AV1_FPS_AT_1080P[preset]}fps "
        f"at 1080p, below the {TYPICAL_SOURCE_FPS}fps most sources arrive at"
    )


@pytest.mark.parametrize("name", ["H264", "AV1", "VP8", "VP9"])
@pytest.mark.parametrize("fps", [24, 30, 60])
def test_keyframe_interval_is_one_second_at_any_rate(name: str, fps: int):
    """The GOP is a duration, not a frame count.

    A fixed 60 frames is 1s at 60fps but 2s at 30 and 2.5s at 24, so the
    viewer who waits longest for a key frame is the one on the slowest
    stream - the opposite of what is wanted. The reference asks for
    `keyint={fps}` / `-g {fps}` at every rate.

    H265 is not covered here: x265's `keyint` *is* `gop_size`, which is set
    on the codec context rather than in its parameter string (verified by
    encoding: IRAP every 30 frames at 30fps and every 60 at 60fps - one
    second either way).
    """
    options = encoder_options(VIDEO_CODECS[name], bitrate=8_000_000, fps=fps)
    blob = " ".join(str(v) for v in options.values())
    found = {int(m) for m in re.findall(r"keyint=(\d+)", blob)}
    if "kf_max_dist" in options:
        found.add(int(options["kf_max_dist"]))
    assert fps in found, f"asks for keyint {found}, not {fps}: {blob}"


def test_restart_tally_collapses_repeats(logs):
    """A source that never opens must not log a traceback forever."""
    tally = RestartTally(get_logger("test"), "video")
    for _ in range(60):
        tally.record("could not open the source", exc_info=True)

    verbose = [r for r in logs.records if "attempt " in r.message]
    summary = [r for r in logs.records if "still failing" in r.message]
    assert len(verbose) == RestartTally.VERBOSE_FAILURES
    assert summary, "a repeating failure must eventually be summarised"
    assert len(logs.records) < 10, f"{len(logs.records)} records for 60 failures"
    assert verbose[0].has_exception
    assert not summary[-1].has_exception


def test_restart_tally_says_how_many_times_and_resets_on_recovery(logs):
    tally = RestartTally(get_logger("test"), "audio")
    for _ in range(RestartTally.VERBOSE_FAILURES + RestartTally.SUMMARY_EVERY):
        tally.record("source failed")
    assert (
        "attempts"
        in [r for r in logs.records if "still failing" in r.message][-1].message
    )

    tally.ok()
    assert tally.count == 0
    logs.records.clear()
    tally.record("a fresh, unrelated failure")
    assert len(logs.records) == 1, "a recovered source must log verbosely again"
    assert "attempt 1" in logs.records[0].message


def test_a_single_slip_warns_once_and_is_corrected(logs, fast_time):
    """One hitch must not become a permanent offset, or a permanent log line.

    The offset is born once - a startup slip, or a source stall - and then
    frozen, because the source is paced at the same rate as the sender and
    will not hand frames over any faster. So an offset under the give-up
    threshold is carried for the whole session: with a 2s threshold a 1.9s
    offset never trips it, which is a warning printed once and a stream that
    stays 1.9s out for as long as it runs.
    """
    interval = 0.02

    def stall(i: int) -> None:
        time.sleep(interval / fast_time)
        if i == 10:
            time.sleep(1.9 / fast_time)

    sent = _run_sender(_Packets(400, before=stall), interval, stop_after=140)

    messages = logs.messages
    warnings = [m for m in messages if "behind schedule" in m]
    assert len(sent) >= 130, f"only {len(sent)} frames sent"
    assert any("rejoined the clock" in m for m in messages), messages[-6:]
    assert len(warnings) <= 3, (
        f"{len(warnings)} warnings over {len(sent)} frames looks like "
        f"per-frame logging, not per-episode: {warnings[:3]}"
    )


@pytest.mark.usefixtures("fast_time")
def test_a_failing_source_reports_its_first_frame_and_how_far_it_got(logs):
    """A source that works says so, and one that dies says what was lost: the
    old log said only "source failed"."""
    sent = _run_sender(_Packets(12, fail=True), 0.001, stop_after=13)

    assert len(sent) == 13, "the sender must restart the source after it fails"
    messages = logs.messages
    assert any("first frame from" in m for m in messages), messages
    failure = [m for m in messages if "failed after" in m or "ended after" in m]
    assert failure and "12 frames" in failure[0], messages


class _Dave:
    protocol_version = 1

    def __init__(self, members: set[int]) -> None:
        self.connected_user_ids = members
        self.ready_event = asyncio.Event()
        self.downgraded_event = asyncio.Event()


def _connection(dave: _Dave) -> SimpleNamespace:
    return SimpleNamespace(dave_manager=dave, logger=get_logger("test"))


async def test_a_solo_stream_does_not_wait_for_a_dave_group():
    """No other member means no group can form, and nobody to decrypt for.

    Waiting was bounded at 60s, so a Go Live with an empty channel sat for a
    full minute before sending anything - which is what "the stream does not
    start when nobody is watching" was.
    """
    await asyncio.wait_for(
        StreamConnection.wait_dave_ready(_connection(_Dave(set()))), 0.5
    )


async def test_someone_present_waits_then_carries_on_without_a_group(monkeypatch):
    """With another member a group can form, so the wait is worth having."""
    monkeypatch.setattr(stream_connection, "DAVE_WAIT_SECONDS", 0.05)
    loop = asyncio.get_running_loop()
    started = loop.time()
    await StreamConnection.wait_dave_ready(_connection(_Dave({1234})))
    assert loop.time() - started >= 0.05


@pytest.mark.parametrize("signal", ["downgraded_event", "ready_event"])
async def test_a_downgrade_or_a_ready_group_ends_the_wait_at_once(signal: str):
    dave = _Dave({1234})
    loop = asyncio.get_running_loop()
    waiting = asyncio.ensure_future(StreamConnection.wait_dave_ready(_connection(dave)))
    await asyncio.sleep(0.1)
    assert not waiting.done()
    started = loop.time()
    getattr(dave, signal).set()
    await asyncio.wait_for(waiting, 1)
    assert loop.time() - started < 0.05, f"{signal} was not noticed at once"
