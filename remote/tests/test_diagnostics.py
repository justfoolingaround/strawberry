"""The device survey as the application keeps and applies it, without measuring:
the store, the survey's state, the report, the quality plan's clamps, and how
sources are told which renditions the device plays best."""

from __future__ import annotations

import asyncio
import os
import platform
import threading
from pathlib import Path

import pytest

from strawberry_remote.core.media.accel import SOFTWARE_ONLY, Acceleration
from strawberry_remote.core.media.probe import PlanPoint, ProbeJob, ProbeResult, Survey
from strawberry_remote.core.media.source import ProbedVideo
from strawberry_remote.diagnostics import DeviceProfile, DeviceStore, report
from strawberry_remote.diagnostics import service as diagnostics_service
from strawberry_remote.ext.api import SourcePreference
from strawberry_remote.ext.registry import Extensions
from strawberry_remote.ext.twitch.variants import pick
from strawberry_remote.ext.yt_dlp import engine
from strawberry_remote.ext.yt_dlp.constants import format_for
from strawberry_remote.ext.yt_dlp.extension import YtDlpExtension
from strawberry_remote.models import Settings
from strawberry_remote.quality.plan import (
    grow_floor,
    max_height,
    measured_move,
    passthrough_point,
    point_bitrate,
    stage_key,
    stream_plan,
    within,
)

from .support.device import (
    CLIP,
    JOBS,
    P720_30,
    P720_60,
    P1080_30,
    V4L2,
    Scripted,
    Told,
    advice,
    measured,
    survey_of,
)
from .support.extensions import of
from .support.webui import until

AUTO = Settings(resolution="auto", fps="auto")


@pytest.fixture(autouse=True)
def _no_real_probes(monkeypatch):
    """A probe runs in a child process and takes seconds: here it is made up."""
    monkeypatch.setattr(diagnostics_service, "run_job", measured)


# -- the store ---------------------------------------------------------------


def test_a_saved_survey_is_loaded_back_as_it_was(tmp_path):
    made = survey_of(advice(P720_60, P1080_30), (measured(JOBS[1]),))
    store = DeviceStore(tmp_path / "state" / "device.json")
    store.save(made)
    assert DeviceStore(store.path).load() == made


def test_nothing_saved_is_no_survey(tmp_path):
    assert DeviceStore(tmp_path / "device.json").load() is None


def test_in_memory_the_survey_lasts_as_long_as_the_store():
    store = DeviceStore(None)
    assert store.load() is None
    made = survey_of(advice(P720_30))
    store.save(made)
    assert store.load() == made


def _elsewhere() -> str:
    return "aarch64" if platform.machine() != "aarch64" else "x86_64"


@pytest.mark.parametrize(
    "changed",
    [
        {"version": 0},
        {"cpus": (os.cpu_count() or 1) + 4},
        {"pyav": "0.0.1"},
        {"libavcodec": "1.2.3"},
        {"machine": _elsewhere()},
    ],
    ids=["older probes", "other cores", "other pyav", "other ffmpeg", "other machine"],
)
def test_a_survey_made_elsewhere_is_ignored_and_says_so(tmp_path, logs, changed):
    path = tmp_path / "device.json"
    _ = path.write_text(survey_of(advice(P720_60), **changed).model_dump_json())
    assert DeviceStore(path).load() is None
    assert "run it again" in logs.text


@pytest.mark.parametrize(
    "content", ["{not json", '{"version": 1}', ""], ids=["broken", "partial", "empty"]
)
def test_an_unreadable_survey_is_ignored_with_a_warning(tmp_path, logs, content):
    path = tmp_path / "device.json"
    _ = path.write_text(content)
    assert DeviceStore(path).load() is None
    assert any("unreadable" in e.message for e in logs.at("WARNING"))


def test_saving_replaces_the_file_and_leaves_no_scratch_file(tmp_path):
    path = tmp_path / "device.json"
    store = DeviceStore(path)
    store.save(survey_of(advice(P720_30)))
    newer = survey_of(advice(P720_60, P1080_30))
    store.save(newer)
    assert [p.name for p in tmp_path.iterdir()] == ["device.json"]
    assert DeviceStore(path).load() == newer


def _fail_writing(monkeypatch):
    def refuse(self, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(Survey, "model_dump_json", refuse)


def _fail_replacing(monkeypatch):
    def refuse(self, target):
        raise OSError("read-only file system")

    monkeypatch.setattr(Path, "replace", refuse)


@pytest.mark.parametrize(
    "fail", [_fail_writing, _fail_replacing], ids=["writing", "replacing"]
)
def test_a_failed_save_keeps_the_old_survey_whole(tmp_path, monkeypatch, fail):
    path = tmp_path / "device.json"
    old = survey_of(advice(P720_30))
    DeviceStore(path).save(old)
    before = path.read_bytes()
    fail(monkeypatch)
    with pytest.raises(OSError):
        DeviceStore(path).save(survey_of(advice(P720_60)))
    monkeypatch.undo()
    assert path.read_bytes() == before
    assert [p.name for p in tmp_path.iterdir()] == ["device.json"]
    assert DeviceStore(path).load() == old


# -- the survey's state ------------------------------------------------------


class Calls:
    """Counts `changed` and `finished`, which the profile calls on the loop."""

    def __init__(self) -> None:
        self.changed = 0
        self.finished = 0

    def change(self) -> None:
        self.changed += 1

    def finish(self) -> None:
        self.finished += 1


async def test_a_survey_runs_then_is_kept_and_applied(tmp_path):
    made = survey_of(advice(P720_60, P1080_30))
    surveyor = Scripted(made)
    store = DeviceStore(tmp_path / "device.json")
    profile = DeviceProfile(store, surveyor)
    assert profile.status().state == "idle" and profile.survey is None
    calls = Calls()
    assert profile.begin()
    running = asyncio.create_task(profile.run(calls.change, calls.finish))
    await until(lambda: calls.changed == 1, "the first probe")
    status = profile.status()
    assert status.state == "running" and profile.running
    assert status.results == (measured(JOBS[0]),) and status.survey is None
    surveyor.gate.set()
    await running
    status = profile.status()
    assert status.state == "done" and not profile.running
    assert status.results == tuple(measured(j) for j in JOBS)
    assert status.survey == made and profile.survey == made
    assert (calls.changed, calls.finished) == (len(JOBS), 1)
    assert store.load() == made
    assert DeviceProfile(store).status().state == "done", "kept across restarts"


async def test_a_failed_survey_says_why_and_keeps_the_last_good_one(logs):
    kept = survey_of(advice(P720_30))
    store = DeviceStore(None)
    store.save(kept)
    surveyor = Scripted(survey_of(advice(P720_60)), failure=RuntimeError("boom"))
    surveyor.gate.set()
    profile = DeviceProfile(store, surveyor)
    assert profile.status().state == "done"
    calls = Calls()
    assert profile.begin()
    await profile.run(calls.change, calls.finish)
    status = profile.status()
    assert status.state == "failed" and status.error == "RuntimeError: boom"
    assert status.survey == kept and store.load() == kept
    assert calls.finished == 1
    assert any(e.has_exception for e in logs.at("ERROR"))


async def test_a_cancelled_survey_stops_before_the_next_probe():
    surveyor = Scripted(survey_of(advice(P720_60)))
    profile = DeviceProfile(DeviceStore(None), surveyor)
    assert not profile.cancel(), "nothing to cancel"
    calls = Calls()
    assert profile.begin()
    running = asyncio.create_task(profile.run(calls.change, calls.finish))
    await until(lambda: calls.changed == 1, "the first probe")
    assert profile.cancel()
    surveyor.gate.set()
    await running
    status = profile.status()
    assert status.state == "cancelled" and status.error is None
    assert status.results == (measured(JOBS[0]),), "no probe after the cancel"
    assert status.survey is None and calls.finished == 1


async def test_a_survey_cancelled_during_its_last_probe_is_not_kept():
    """The bug this catches: a cancel during the last probe was ignored; the
    survey was saved and applied as though nobody had asked it to stop."""
    store = DeviceStore(None)
    last = threading.Event()

    def surveyor(progress, runner):
        for job in JOBS:
            progress(runner(job))
        assert last.wait(10), "the test never let the last probe end"
        return survey_of(advice(P720_60))

    profile = DeviceProfile(store, surveyor)
    calls = Calls()
    assert profile.begin()
    running = asyncio.create_task(profile.run(calls.change, calls.finish))
    await until(lambda: calls.changed == len(JOBS), "the last probe")
    assert profile.cancel()
    last.set()
    await running
    assert profile.status().state == "cancelled"
    assert profile.survey is None and store.load() is None


async def test_only_one_survey_runs_at_a_time_and_the_next_starts_clean():
    surveyor = Scripted(survey_of(advice(P720_60)), failure=ValueError("bad"))
    profile = DeviceProfile(DeviceStore(None), surveyor)
    assert profile.begin()
    assert not profile.begin(), "the slot is taken"
    surveyor.gate.set()
    await profile.run(lambda: None, lambda: None)
    assert profile.status().state == "failed"
    surveyor.failure = None
    assert profile.begin()
    fresh = profile.status()
    assert fresh.state == "running" and fresh.error is None and fresh.results == ()


async def test_a_survey_that_cannot_be_saved_is_still_used(tmp_path, logs):
    blocker = tmp_path / "a file"
    _ = blocker.write_text("")
    made = survey_of(advice(P720_60))
    surveyor = Scripted(made)
    surveyor.gate.set()
    profile = DeviceProfile(DeviceStore(blocker / "device.json"), surveyor)
    assert profile.begin()
    await profile.run(lambda: None, lambda: None)
    assert profile.status().state == "done" and profile.survey == made
    assert any("could not be saved" in e.message for e in logs.at("WARNING"))


def _profile(made: Survey) -> DeviceProfile:
    store = DeviceStore(None)
    store.save(made)
    return DeviceProfile(store)


def test_hardware_off_is_software_only_whatever_the_survey_found():
    found = advice(P720_60, decoders=(("h264", V4L2),), codecs=("avc1",))
    profile = _profile(survey_of(found.model_copy(update={"encoder": "h264_vaapi"})))
    assert profile.acceleration("off") == SOFTWARE_ONLY
    assert profile.recommendation("off") is None
    assert profile.preference("off") == SourcePreference()
    assert profile.acceleration("auto") == Acceleration(
        encoder="h264_vaapi", decoders=(("h264", V4L2),), scale="bilinear"
    )


def test_without_a_survey_everything_is_software_and_unlimited():
    profile = DeviceProfile(DeviceStore(None))
    assert profile.acceleration("auto") == SOFTWARE_ONLY
    assert profile.preference("auto") == SourcePreference()


def test_the_preference_is_what_the_device_keeps_up_with_best_first():
    profile = _profile(
        survey_of(
            advice(P1080_30, P720_60, decoders=(("h264", V4L2),), codecs=("avc1",))
        )
    )
    assert profile.preference("auto") == SourcePreference(
        points=((1080, 30), (720, 60)), codecs=("avc1",)
    )


@pytest.mark.parametrize(
    "decoders",
    [(), (("hevc", "hevc_v4l2m2m"),), (("h264", "software"),)],
    ids=["software", "another family", "software named"],
)
def test_codecs_are_preferred_only_for_a_hardware_h264_decoder(decoders):
    profile = _profile(survey_of(advice(P720_60, decoders=decoders, codecs=("avc1",))))
    assert profile.preference("auto") == SourcePreference(points=((720, 60),))


# -- the report --------------------------------------------------------------


def test_the_report_tells_every_probe_and_the_advice_but_no_path():
    failed = ProbeResult(
        job=ProbeJob(kind="encode", width=1920, height=1080, fps=60, encoder="x"),
        status="unavailable",
        reason="runtime_missing",
        explanation="no usable NVIDIA driver was found",
        remedy="install the NVIDIA driver",
    )
    made = survey_of(
        advice(P720_60, decoders=(("h264", V4L2),), codecs=("avc1",)),
        (*(measured(j) for j in JOBS), failed),
    )
    lines = report(made)
    text = "\n".join(lines)
    assert CLIP not in text and "/tmp" not in text
    assert "clip " not in text, "the clip is made, not measured: not listed"
    assert f"{made.cpus} cores" in lines[0] and made.pyav in lines[0]
    assert any(line.startswith("encode libx264 1280x720@60") for line in lines)
    assert any("install the NVIDIA driver" in line for line in lines)
    assert f"decoders: h264 on {V4L2}" in lines
    assert "keeps up with: 720p60" in lines
    assert "fetches first: avc1" in lines


def test_a_report_with_nothing_found_says_so():
    lines = report(survey_of(advice()))
    assert "decoders: software" in lines
    assert "keeps up with: nothing measured" in lines
    assert not any(line.startswith("fetches first") for line in lines)


# -- the quality plan --------------------------------------------------------

BOTH = advice(P720_60, P1080_30)
"""A device that makes 720p60 and 1080p30, but not 1080p60."""


def test_without_a_survey_nothing_is_cut_down():
    assert within(None, (1920, 1080, 60)) == (1920, 1080, 60)


def test_a_size_is_cut_to_the_best_point_at_its_rate():
    assert within(BOTH, (1920, 1080, 60)) == (1280, 720, 60)
    assert within(BOTH, (1920, 1080, 30)) == (1920, 1080, 30)
    assert within(BOTH, (854, 480, 30)) == (854, 480, 30), "smaller stays"
    assert within(advice(P1080_30), (1920, 1080, 60)) == (1920, 1080, 30)


def test_a_survey_that_found_nothing_falls_back_to_480p30():
    assert within(advice(), (1920, 1080, 60)) == (854, 480, 30)
    assert within(advice(), (640, 360, 60)) == (640, 360, 30)


def test_auto_starts_within_what_the_device_keeps_up_with():
    plan = stream_plan(AUTO, caps=advice(P720_30))
    assert (plan.width, plan.height, plan.fps) == (1280, 720, 30)
    assert stream_plan(AUTO, caps=BOTH).height == 1080
    fallback = stream_plan(AUTO, caps=advice())
    assert (fallback.width, fallback.height, fallback.fps) == (854, 480, 30)


def test_an_explicit_choice_is_kept_as_made():
    chosen = Settings(resolution="1080p", fps=60)
    plan = stream_plan(chosen, caps=advice(P720_30))
    assert (plan.width, plan.height, plan.fps) == (1920, 1080, 60)


def test_only_the_half_left_to_auto_is_cut_down():
    size_chosen = stream_plan(
        Settings(resolution="1080p", fps="auto"), (1920, 1080, 60)
    )
    assert (size_chosen.height, size_chosen.fps) == (1080, 60), "no survey: no cut"
    size_chosen = stream_plan(
        Settings(resolution="1080p", fps="auto"), (1920, 1080, 60), advice(P720_30)
    )
    assert (size_chosen.width, size_chosen.height, size_chosen.fps) == (1920, 1080, 30)
    rate_chosen = stream_plan(Settings(resolution="auto", fps=60), caps=advice(P720_30))
    assert (rate_chosen.width, rate_chosen.height, rate_chosen.fps) == (1280, 720, 60)


def test_a_lower_rate_than_any_measured_keeps_the_size_the_device_makes():
    plan = stream_plan(Settings(resolution="auto", fps=15), caps=advice(P1080_30))
    assert (plan.width, plan.height, plan.fps) == (1920, 1080, 15)


def test_auto_grows_to_the_best_point_at_the_items_rate():
    grown = grow_floor(AUTO, None, (1920, 1080, 60.0), BOTH)
    assert grown == (1280, 720, 60), "720p60 beats 1080p30 for a 60 fps item"
    assert grow_floor(AUTO, None, (1920, 1080, 30.0), BOTH) is None, "already there"
    assert grow_floor(AUTO, None, (1920, 1080, 60.0)) == (1920, 1080, 60)


def _pi_caps():
    """A Pi 4 as measured: 720p60 and 1080p30 sent whole on the media block, and
    from a 1080p60 source only 1080p30, decoding on the CPU."""
    top = PlanPoint(width=1920, height=1080, fps=60)
    hw = [
        q.model_copy(update={"decoder": V4L2, "encoder": V4L2}) for q in BOTH.qualified
    ]
    move = P1080_30.model_copy(
        update={"source": top, "encoder": V4L2, "decoder": "software", "realtime": 1.39}
    )
    return BOTH.model_copy(
        update={
            "qualified": tuple(hw),
            "decoders": (("h264", V4L2),),
            "transitions": (move,),
        }
    )


def test_a_big_source_goes_out_as_what_was_measured_from_a_big_source():
    """720p60 from a 1080p60 file means scaling on the CPU: measured at 0.81x on a
    Pi. 1080p30 from it was measured to keep up, so that is what is sent."""
    caps = _pi_caps()
    assert grow_floor(AUTO, None, (1920, 1080, 60.0), caps) is None, "starts at 1080p30"
    assert grow_floor(AUTO, (1280, 720, 60), (1920, 1080, 60.0), caps) == (
        1920,
        1080,
        30,
    )
    # Sent whole: what was measured for that size itself applies.
    assert grow_floor(AUTO, None, (1280, 720, 60.0), caps) == (1280, 720, 60)
    assert grow_floor(AUTO, None, (1280, 720, 59.94), caps) == (1280, 720, 60)
    assert grow_floor(AUTO, None, (1280, 720, 60.5), caps) == (1280, 720, 60)
    assert grow_floor(AUTO, None, (1920, 1080, 30.0), caps) is None
    # A choice made by hand is kept as made.
    chosen = Settings(resolution="720p", fps=60)
    assert grow_floor(chosen, (1280, 720, 60), (1920, 1080, 60.0), caps) is None


def test_a_big_source_is_decoded_as_the_survey_measured_it():
    store = DeviceStore(None)
    store.save(survey_of(_pi_caps()))
    device = DeviceProfile(store)
    moved = device.acceleration_for("auto", (1920, 1080, 60.0), (1920, 1080, 30))
    assert moved.decoder_for("h264") == "software" and moved.encoder == V4L2
    whole = device.acceleration_for("auto", (1920, 1080, 30.0), (1920, 1080, 30))
    assert (whole.decoder_for("h264"), whole.encoder) == (V4L2, V4L2), "as measured"
    unknown = device.acceleration_for("auto", None, (1920, 1080, 30))
    assert (unknown.decoder_for("h264"), unknown.encoder) == (V4L2, V4L2), "its size"
    assert device.acceleration_for("off", (1920, 1080, 60.0), (1920, 1080, 30)) == (
        SOFTWARE_ONLY
    )


def test_what_was_measured_on_a_1080p_source_does_not_speak_for_a_4k_one():
    """The bug this catches: a conversion measured from 1080p60 was used for any
    source, a 4K one included, by the size it made alone."""
    caps = _pi_caps()
    uhd = (3840, 2160, 60.0)
    assert measured_move(caps, uhd, (1920, 1080, 30)) is None
    assert measured_move(caps, (1920, 1080, 60.0), (1920, 1080, 30)) is not None
    assert measured_move(caps, (1920, 1080, 120.0), (1920, 1080, 30)) is None
    nameless = caps.model_copy(
        update={
            "transitions": (caps.transitions[0].model_copy(update={"source": None}),)
        }
    )
    assert measured_move(nameless, (1920, 1080, 60.0), (1920, 1080, 30)) is None
    store = DeviceStore(None)
    store.save(survey_of(caps))
    device = DeviceProfile(store)
    # Nothing measured for one that big: the CPU decodes it, not hardware that
    # kept up only with a clip of the size sent.
    accel = device.acceleration_for("auto", uhd, (1920, 1080, 30))
    assert accel.decoder_for("h264") == "software" and accel.encoder == V4L2


def test_an_item_sent_whole_uses_the_pair_that_qualified_at_its_size():
    """The bug this catches: one decoder was chosen for every point, because it
    saved CPU at one; an item at a point where only software decoding kept up was
    decoded in hardware, by the very pair that failed there."""
    caps = _pi_caps()
    soft_1080 = tuple(
        q.model_copy(update={"decoder": "software"}) if q.point.height == 1080 else q
        for q in caps.qualified
    )
    caps = caps.model_copy(update={"qualified": soft_1080})
    store = DeviceStore(None)
    store.save(survey_of(caps))
    device = DeviceProfile(store)
    assert device.acceleration("auto").decoder_for("h264") == V4L2, "the usual one"
    whole = device.acceleration_for("auto", (1920, 1080, 30.0), (1920, 1080, 30))
    assert whole.decoder_for("h264") == "software"
    small = device.acceleration_for("auto", (1280, 720, 60.0), (1280, 720, 60))
    assert small.decoder_for("h264") == V4L2


def test_a_source_bigger_than_any_measured_gets_the_least_demanding_conversion():
    top = PlanPoint(width=1920, height=1080, fps=60)
    small = P1080_30.model_copy(
        update={"point": PlanPoint(width=1280, height=720, fps=30), "source": top}
    )
    caps = _pi_caps()
    caps = caps.model_copy(update={"transitions": (*caps.transitions, small)})
    assert grow_floor(AUTO, (1280, 720, 60), (3840, 2160, 60.0), caps) == (
        1280,
        720,
        30,
    )
    assert grow_floor(AUTO, (1280, 720, 60), (1920, 1080, 60.0), caps) == (
        1920,
        1080,
        30,
    ), "a source the survey covered still gets the best it measured"


def test_a_source_wider_than_the_stream_is_not_sent_whole():
    """A 2560x1080 film fits 1080p's height, not its width: it is scaled."""
    caps = _pi_caps()
    assert measured_move(caps, (2560, 1080, 30.0), (1920, 1080, 30)) is None
    assert measured_move(caps, (1920, 1080, 30.0), (1920, 1080, 30)) is None
    from strawberry_remote.quality.plan import _sent_whole

    assert not _sent_whole((2560, 1080, 30.0), (1920, 1080, 30))
    assert _sent_whole((1920, 1080, 30.0), (1920, 1080, 30))


def _video(width=1920, height=1080, fps=60.0, **update) -> ProbedVideo:
    base = ProbedVideo(
        codec="h264",
        width=width,
        height=height,
        fps=fps,
        frame_rate=f"{fps}",
        duration=60.0,
        bit_rate=6_000_000,
    )
    return base.model_copy(update=update)


def test_an_item_already_in_the_streams_codec_is_sent_as_it_is():
    """The bug this catches: a 1080p60 H.264 file that needs no re-encode was
    cut to 1080p30 on a Pi and re-encoded, since only re-encodes were planned."""
    assert passthrough_point(AUTO, _video(), "H264") == (1920, 1080, 60)
    assert passthrough_point(AUTO, _video(fps=59.94), "H264") == (1920, 1080, 60)
    assert passthrough_point(AUTO, _video(fps=23.976), "H264") == (1920, 1080, 30)
    small = _video(1280, 720, 30.0, bit_rate=3_000_000)
    assert passthrough_point(AUTO, small, "H264") == (1280, 720, 30)
    assert passthrough_point(AUTO, _video(1280, 720, 30.0), "H264") is None, "6 Mbps"
    plan = stream_plan(AUTO, (1280, 720, 30), _pi_caps(), through=(1920, 1080, 60))
    assert (plan.width, plan.height, plan.fps) == (1920, 1080, 60)
    assert plan.bitrate == point_bitrate(1920, 1080, 60)


def test_an_item_that_cannot_pass_through_is_re_encoded():
    budget = point_bitrate(1920, 1080, 60)
    assert passthrough_point(AUTO, _video(b_frames=True), "H264") is None
    assert passthrough_point(AUTO, _video(codec="vp9"), "H264") is None
    assert passthrough_point(AUTO, _video(bit_rate=budget * 2), "H264") is None
    assert passthrough_point(AUTO, _video(bit_rate=None), "H264") is None, "unknown"
    assert passthrough_point(AUTO, _video(fps=120.0), "H264") is None
    assert passthrough_point(AUTO, _video(3840, 2160), "H264") is None


def test_a_source_the_pacing_cannot_keep_up_with_is_not_passed_through():
    """The bug this catches: a source averaging up to 1.5 times the budget passed
    through, past the 1.4 times the pacer sends at, so its queue grew for good."""
    from strawberry_remote.core.media.encode.constants import PEAK_BITRATE_FACTOR

    budget = point_bitrate(1920, 1080, 60)
    assert passthrough_point(AUTO, _video(bit_rate=budget), "H264") is not None
    over = int(budget * PEAK_BITRATE_FACTOR) + 1
    assert passthrough_point(AUTO, _video(bit_rate=over), "H264") is None
    assert passthrough_point(AUTO, _video(bit_rate=budget + 1), "H264") is None


@pytest.mark.parametrize("pixel_format", ["yuv420p10le", "yuv444p", "yuv422p", None])
def test_a_picture_format_viewers_may_not_decode_is_not_passed_through(pixel_format):
    """The bug this catches: a 10-bit or 4:4:4 H.264 file with no B-frames was
    sent as it was, though Discord's viewers expect 8-bit 4:2:0."""
    assert passthrough_point(AUTO, _video(pixel_format=pixel_format), "H264") is None
    assert passthrough_point(AUTO, _video(pixel_format="yuvj420p"), "H264")
    assert passthrough_point(AUTO, _video(2560, 1080), "H264") is None
    assert passthrough_point(AUTO, _video(codec="hevc"), "H264") is None
    assert passthrough_point(AUTO, _video(codec="hevc"), "H265") == (1920, 1080, 60)
    # A size or rate chosen by hand is what is sent.
    chosen = Settings(resolution="1080p", fps="auto")
    assert passthrough_point(chosen, _video(), "H264") is None
    assert passthrough_point(Settings(fps=60), _video(), "H264") is None
    # Chosen while an item passes through: the choice wins at once.
    plan = stream_plan(chosen, None, BOTH, through=(1920, 1080, 60))
    assert (plan.width, plan.height, plan.fps) == (1920, 1080, 30)


def test_growing_never_goes_past_the_item_itself():
    grown = grow_floor(AUTO, (854, 480, 30), (1280, 720, 60.0), advice(P1080_30))
    assert grown == (1280, 720, 30)


def test_an_auto_rate_is_not_grown_past_the_device_under_a_chosen_size():
    chosen = Settings(resolution="1080p", fps="auto")
    assert grow_floor(chosen, None, (1920, 1080, 60.0), advice(P720_30)) is None
    assert grow_floor(chosen, None, (1920, 1080, 60.0)) == (1920, 1080, 60)


def test_a_chosen_size_gets_the_rate_measured_at_that_size():
    """The bug this catches: 1080p chosen by hand with an automatic rate came out
    1080p60, a combination the device was never measured to keep up with."""
    plan = stream_plan(Settings(resolution="1080p", fps="auto"), (1920, 1080, 60), BOTH)
    assert (plan.width, plan.height, plan.fps) == (1920, 1080, 30)
    plan = stream_plan(Settings(resolution="720p", fps="auto"), (1920, 1080, 60), BOTH)
    assert (plan.width, plan.height, plan.fps) == (1280, 720, 60)


def test_a_chosen_rate_gets_the_size_measured_at_that_rate():
    plan = stream_plan(Settings(resolution="auto", fps=60), (1920, 1080, 60), BOTH)
    assert (plan.width, plan.height, plan.fps) == (1280, 720, 60)
    plan = stream_plan(Settings(resolution="auto", fps=30), (1920, 1080, 30), BOTH)
    assert (plan.width, plan.height, plan.fps) == (1920, 1080, 30)


def test_the_tallest_fetch_is_the_tallest_the_device_keeps_up_with():
    assert max_height(AUTO) == 1080
    assert max_height(AUTO, advice(P720_60, P720_30)) == 720
    assert max_height(Settings(resolution="480p"), BOTH) == 480
    assert max_height(Settings(resolution="1080p"), advice(P720_30)) == 1080


def test_a_device_that_keeps_up_with_nothing_fetches_no_more_than_it_sends():
    assert max_height(AUTO, advice()) == stream_plan(AUTO, caps=advice()).height


def test_the_hardware_setting_decides_how_the_stage_is_made():
    assert stage_key(AUTO) != stage_key(AUTO.model_copy(update={"hardware": "off"}))


# -- sources told what the device plays best ---------------------------------


def _selectors(chosen: str) -> list[str]:
    return chosen.split("/")


def test_without_a_preference_the_format_is_the_plain_best():
    assert format_for(720, (), ()) == format_for(720)
    assert _selectors(format_for(720))[0].startswith("bestvideo[height<=720][protocol")


def test_the_format_asks_for_each_point_its_codecs_first_then_the_plain_best():
    chosen = _selectors(format_for(1080, ((1080, 30), (720, 60)), ("avc1",)))
    tail = "[protocol^=http][format_note!*=Premium]+bestaudio[protocol^=http]"
    assert chosen[:4] == [
        f"bestvideo[height<=1080][fps<=30][vcodec^=avc1]{tail}",
        f"bestvideo[height<=1080][fps<=30]{tail}",
        f"bestvideo[height<=720][fps>30][vcodec^=avc1]{tail}",
        f"bestvideo[height<=720][fps>30]{tail}",
    ]
    assert "/".join(chosen[4:]) == format_for(1080)


def test_a_point_never_asks_for_more_than_the_height_allowed():
    chosen = _selectors(format_for(480, ((1080, 60),)))
    assert chosen[0].startswith("bestvideo[height<=480][fps>30][protocol")


def test_yt_dlp_is_asked_with_the_preference_it_was_given(monkeypatch):
    asked: list[dict[str, object]] = []

    def extract(url: str, options: dict[str, object]) -> dict[str, object]:
        asked.append(options)
        return {"title": "T", "url": "https://v.example/all"}

    monkeypatch.setattr(engine, "extract", extract)
    extension = YtDlpExtension()
    preference = SourcePreference(points=((720, 60),), codecs=("avc1",))
    extension.prefer(preference)
    _ = extension.service().streams("https://youtu.be/x", max_height=1080)
    assert asked[0]["format"] == format_for(1080, ((720, 60),), ("avc1",))


MASTER = """#EXTM3U
#EXT-X-STREAM-INF:BANDWIDTH=160000,CODECS="mp4a.40.2",VIDEO="audio_only"
https://cdn.example/audio_only.m3u8
#EXT-X-STREAM-INF:BANDWIDTH=6000000,RESOLUTION=1920x1080,FRAME-RATE=60.000
https://cdn.example/1080p60.m3u8
#EXT-X-STREAM-INF:BANDWIDTH=3000000,RESOLUTION=1280x720,FRAME-RATE=60.000
https://cdn.example/720p60.m3u8
#EXT-X-STREAM-INF:BANDWIDTH=2000000,RESOLUTION=1280x720,FRAME-RATE=30.000
https://cdn.example/720p30.m3u8
#EXT-X-STREAM-INF:BANDWIDTH=1000000,RESOLUTION=852x480,FRAME-RATE=30.000
https://cdn.example/480p30.m3u8
"""


@pytest.mark.parametrize(
    ("points", "expected"),
    [
        ((), "1080p60"),
        (((1080, 30), (720, 60)), "720p60"),
        (((1080, 30),), "720p30"),
        (((720, 30),), "720p30"),
        (((480, 30),), "480p30"),
    ],
    ids=["no survey", "720p60 and 1080p30", "30 fps only", "720p30", "480p30"],
)
def test_twitch_takes_the_best_variant_the_device_keeps_up_with(points, expected):
    assert pick(MASTER, 1080, points) == f"https://cdn.example/{expected}.m3u8"


def test_twitch_still_keeps_to_the_height_asked():
    assert pick(MASTER, 720, ((1080, 60),)) == "https://cdn.example/720p60.m3u8"


async def test_every_source_hears_the_preference_even_one_loaded_later():
    early, late = Told(), Told()
    extensions = Extensions([of(early, "early"), of(late, "late")])
    await extensions.load("early")
    assert early.told == [SourcePreference()], "told the default on load"
    first = SourcePreference(points=((720, 60),))
    second = SourcePreference(points=((1080, 30),), codecs=("avc1",))
    extensions.prefer(first)
    extensions.prefer(second)
    assert early.told == [SourcePreference(), first, second]
    assert late.told == [], "its code is not loaded yet"
    await extensions.load("late")
    assert late.told == [second], "only the one in force"
    await extensions.close()
