"""The device survey: why a probe failed, how a hung one is stopped, and what
the measurements recommend (from a scripted runner, not real probes)."""

from __future__ import annotations

import importlib
import time
from pathlib import Path

import pytest

from strawberry_remote.core.media.accel import SOFTWARE
from strawberry_remote.core.media.accel.constants import (
    CUVID_H264,
    NVENC_H264,
    V4L2_H264,
)
from strawberry_remote.core.media.probe import (
    PlanPoint,
    ProbeJob,
    ProbeResult,
    supervise,
)
from strawberry_remote.core.media.probe.classify import classify, scrub

survey_module = importlib.import_module("strawberry_remote.core.media.probe.survey")


# -- reasons ---------------------------------------------------------------------


def test_an_old_nvidia_driver_is_named_with_the_version_needed() -> None:
    reason = classify(
        "Driver does not support the required nvenc API version. "
        + "Required: 13.0 Found: 12.2\n"
        + "The minimum required Nvidia driver for nvenc is 570.0 or newer"
    )
    assert reason.code == "driver_too_old"
    assert "570.0" in reason.explanation and "12.2" in reason.explanation
    assert reason.remedy == "update the NVIDIA driver to 570.0"


def test_a_missing_quick_sync_runtime_says_what_to_install() -> None:
    reason = classify("Error initializing an MFX session: -9.")
    assert reason.code == "runtime_missing"
    assert "libmfx1" in reason.remedy


@pytest.mark.parametrize(
    ("text", "code"),
    [
        ("open /dev/video11: Permission denied", "permission"),
        ("Could not find a valid device", "device_missing"),
        ("ioctl(VIDIOC_STREAMON): No such process", "refused"),
        ("Unknown encoder 'h264_amf'", "unavailable"),
    ],
)
def test_common_failures_have_a_reason(text: str, code: str) -> None:
    assert classify(text).code == code


def test_an_unknown_failure_is_shown_without_paths_or_addresses() -> None:
    reason = classify(
        "\n  segfault in /home/someone/.venv/lib/libfoo.so at 0xdeadbeef\n"
    )
    assert reason.code == "error"
    assert "/home" not in reason.explanation and "someone" not in reason.explanation
    assert "0xdeadbeef" not in reason.explanation
    assert reason.explanation.startswith("segfault in")
    assert len(scrub("x" * 1000)) == 200


# -- the supervisor --------------------------------------------------------------


@pytest.fixture
def fake_worker(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(supervise, "WORKER_MODULE", "tests.support.fake_probe")


def _job(behaviour: str, clip: str = "") -> ProbeJob:
    return ProbeJob(
        kind="encode", width=64, height=48, fps=30, encoder=behaviour, clip=clip
    )


@pytest.mark.usefixtures("fake_worker")
def test_the_worker_s_answer_is_its_last_json_line() -> None:
    result = supervise.run_job(_job("answer"))
    assert (result.status, result.fps) == ("ok", 99.0)


@pytest.mark.usefixtures("fake_worker")
def test_a_crashed_probe_is_a_failure_with_its_reason() -> None:
    result = supervise.run_job(_job("crash"))
    assert (result.status, result.reason) == ("failed", "crashed")
    assert "exit 3" in result.explanation
    assert "render groups" in result.remedy


@pytest.mark.usefixtures("fake_worker")
@pytest.mark.parametrize(
    ("behaviour", "reason"),
    [("garble", "malformed"), ("stranger", "malformed"), ("answer-crash", "crashed")],
)
def test_an_answer_that_cannot_be_trusted_is_a_failure(
    behaviour: str, reason: str
) -> None:
    """A garbled answer, one for another job, or one followed by a crash (a
    driver dying on teardown) must not count as a measurement."""
    result = supervise.run_job(_job(behaviour))
    assert (result.status, result.reason) == ("failed", reason)
    assert result.fps == 0.0


@pytest.mark.usefixtures("fake_worker")
def test_a_hung_probe_is_killed_with_everything_it_started(tmp_path: Path) -> None:
    """A wedged driver must not hold the survey, nor leave an ffmpeg behind."""
    note = tmp_path / "grandchild.pid"
    started = time.monotonic()
    result = supervise.run_job(_job("orphan", str(note)), timeout=2)
    assert time.monotonic() - started < 10
    assert (result.status, result.reason) == ("timeout", "timeout")
    grandchild = int(note.read_text())
    assert _gone(grandchild), "the probe's own child outlived it"


def _gone(pid: int) -> bool:
    """Dead or a zombie waiting for init to reap it, within 3 s."""
    status = Path(f"/proc/{pid}/status")
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        try:
            state = next(
                line
                for line in status.read_text().splitlines()
                if line.startswith("State:")
            )
        except FileNotFoundError:
            return True
        if "Z" in state.split()[1]:
            return True
        time.sleep(0.05)
    return False


# -- the recommendation ----------------------------------------------------------

Pipeline = tuple[str, str, int, int]


class _Script:
    """A runner that answers from tables, and remembers what it was asked."""

    def __init__(
        self,
        encodes: dict[tuple[str, int], float],
        pipelines: dict[Pipeline, tuple[float, float]],
        decoders: tuple[str, ...] = (SOFTWARE,),
        refused: frozenset[tuple[str, int]] = frozenset(),
        from_top: dict[Pipeline, tuple[float, float]] | None = None,
    ) -> None:
        self.encodes = encodes
        self.pipelines = pipelines
        self.from_top = from_top or {}
        self.decoders = decoders
        self.refused = refused
        self.asked: list[ProbeJob] = []

    def __call__(self, job: ProbeJob) -> ProbeResult:
        self.asked.append(job)
        if job.kind == "fixture":
            return ProbeResult(job=job, status="ok")
        if job.kind == "decode":
            ok = job.decoder in self.decoders
            return ProbeResult(job=job, status="ok" if ok else "failed", reason="x")
        if job.kind == "encode":
            if (job.encoder, job.height) in self.refused:
                return ProbeResult(job=job, status="failed", reason="refused")
            fps = self.encodes.get((job.encoder, job.height))
            if fps is None:
                return ProbeResult(job=job, status="failed", reason="driver_too_old")
            return ProbeResult(job=job, status="ok", fps=fps)
        key = (job.encoder, job.decoder, job.height, job.fps)
        own = f"clip-{job.width}x{job.height}-{job.fps}.mp4"
        table = self.pipelines if job.clip.endswith(own) else self.from_top
        realtime, cores = table.get(key, (0.0, 0.0))
        status = "ok" if realtime else "failed"
        return ProbeResult(job=job, status=status, realtime=realtime, cores=cores)


def _survey(
    monkeypatch: pytest.MonkeyPatch,
    script: _Script,
    encoders: list[str],
    decoders: list[str],
    cpus: int,
):
    monkeypatch.setattr(survey_module, "candidates", lambda: (encoders, decoders))
    monkeypatch.setattr(survey_module.os, "cpu_count", lambda: cpus)
    return survey_module.survey(runner=script)


def test_probes_run_at_the_stream_s_bitrate_and_report_no_private_paths(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Progress goes to the remote and the logs: the scratch clip's path names
    the temp folder. Encoders are timed at the bitrate the stream would use."""
    script = _pi_like()
    monkeypatch.setattr(survey_module, "candidates", lambda: ([V4L2_H264], [SOFTWARE]))
    monkeypatch.setattr(survey_module.os, "cpu_count", lambda: 4)
    heard: list[ProbeResult] = []
    made = survey_module.survey(
        heard.append, runner=script, bitrate=lambda w, h, fps: w * h * fps // 100
    )
    assert heard and all(r.job.clip == "" for r in heard)
    assert all(r.job.clip == "" for r in made.results)
    assert any(j.clip for j in script.asked), "the probes themselves get the clip"
    timed = [j for j in script.asked if j.kind in ("encode", "pipeline")]
    assert timed and all(j.bitrate == j.width * j.height * j.fps // 100 for j in timed)
    assert all(j.bitrate == 0 for j in script.asked if j.kind == "fixture")


def _pi_like() -> _Script:
    """A Pi 4: its one H.264 block cannot decode and encode 1080p60 together."""
    hw, sw = V4L2_H264, SOFTWARE
    return _Script(
        encodes={(sw, 720): 60.0, (sw, 1080): 25.0, (hw, 720): 166.0, (hw, 1080): 75.0},
        decoders=(sw, hw),
        pipelines={
            (hw, hw, 1080, 60): (0.97, 0.8),
            (hw, sw, 1080, 60): (0.95, 3.3),
            (hw, hw, 720, 60): (1.32, 0.77),
            (hw, sw, 720, 60): (2.00, 2.54),
            (hw, hw, 1080, 30): (1.28, 0.81),
            (hw, sw, 1080, 30): (1.95, 3.23),
            (sw, sw, 720, 30): (2.5, 3.9),
        },
        # Measured on a Pi 4 from a 1080p60 source, 2027-01-01.
        from_top={
            (hw, hw, 1080, 30): (0.69, 0.53),
            (hw, sw, 1080, 30): (1.39, 3.34),
            (hw, sw, 720, 60): (0.81, 3.02),
            (hw, sw, 720, 30): (1.14, 3.03),
        },
    )


def test_a_pi_streams_720p60_and_1080p30_on_its_media_block(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    hw = V4L2_H264
    made = _survey(monkeypatch, _pi_like(), [SOFTWARE, hw], [SOFTWARE, hw], cpus=4)
    advice = made.recommendation
    assert advice.encoder == hw
    assert advice.decoders == (("h264", hw),)
    assert [q.point.label for q in advice.qualified] == ["720p60", "1080p30"]
    assert advice.best(60) == PlanPoint(width=1280, height=720, fps=60)
    assert advice.best(30) == PlanPoint(width=1920, height=1080, fps=30)
    assert advice.prefer_codecs == ("avc1",), "fetch what the block can decode"
    assert advice.acceleration().decoder_for("h264") == hw


def test_a_pi_measures_what_a_1080p60_source_can_become(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Sending 720p60 from 720p60 is not sending it from 1080p60: the block must
    decode twice the pixels, and scaling moves decoding to the CPU. What a big
    source can become is measured from the big clip itself."""
    hw, sw = V4L2_H264, SOFTWARE
    script = _pi_like()
    made = _survey(monkeypatch, script, [sw, hw], [sw, hw], cpus=4)
    moves = made.recommendation.transitions
    top = PlanPoint(width=1920, height=1080, fps=60)
    assert [(q.point.label, q.decoder, q.encoder) for q in moves] == [
        ("1080p30", sw, hw)
    ]
    assert moves[0].source == top and moves[0].realtime == 1.39
    assert any("from 1080p60: 1080p30" in why for why in made.recommendation.rationale)
    from_top = [j for j in script.asked if j.clip.endswith("clip-1920x1080-60.mp4")]
    assert {(j.height, j.fps) for j in from_top if j.kind == "pipeline"} >= {
        (1080, 60),
        (1080, 30),
        (720, 60),
    }


def test_a_device_that_sends_its_largest_clip_whole_measures_no_transitions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    enc = f"ffmpeg:{NVENC_H264}"
    script = _Script(
        encodes={(enc, 720): 275.0, (enc, 1080): 160.0},
        pipelines={(enc, SOFTWARE, 1080, 60): (2.53, 1.27)},
        from_top={(enc, SOFTWARE, 1080, 30): (3.0, 1.0)},
    )
    made = _survey(monkeypatch, script, [SOFTWARE, enc], [SOFTWARE], cpus=12)
    assert made.recommendation.transitions == ()
    top = [j for j in script.asked if j.clip.endswith("clip-1920x1080-60.mp4")]
    assert {(j.height, j.fps) for j in top if j.kind == "pipeline"} == {(1080, 60)}


def test_each_rate_stops_at_the_largest_size_that_keeps_up(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    script = _pi_like()
    hw = V4L2_H264
    _ = _survey(monkeypatch, script, [SOFTWARE, hw], [SOFTWARE, hw], cpus=4)
    timed = {(j.height, j.fps) for j in script.asked if j.kind == "pipeline"}
    assert (480, 30) not in timed and (720, 30) in timed
    assert all(j.clip == "" for j in _survey_results(monkeypatch, script)), (
        "temporary paths are not kept in the survey"
    )


def _survey_results(monkeypatch: pytest.MonkeyPatch, script: _Script) -> list[ProbeJob]:
    hw = V4L2_H264
    made = _survey(monkeypatch, script, [SOFTWARE, hw], [SOFTWARE, hw], cpus=4)
    return [r.job for r in made.results]


def test_a_hardware_decoder_saving_little_of_a_big_cpu_is_left_out(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Half a core matters on a Pi; on twelve it is not worth uncached frames."""
    enc, dec = f"ffmpeg:{NVENC_H264}", CUVID_H264
    script = _Script(
        encodes={(enc, 720): 275.0, (enc, 1080): 160.0, (SOFTWARE, 1080): 223.0},
        decoders=(SOFTWARE, dec),
        pipelines={
            (enc, dec, 1080, 60): (2.65, 1.36),
            (enc, SOFTWARE, 1080, 60): (2.53, 1.27 + 0.6),
            (enc, dec, 1080, 30): (2.62, 0.78),
            (enc, SOFTWARE, 1080, 30): (3.23, 0.92),
            (SOFTWARE, SOFTWARE, 720, 30): (3.6, 1.0),
        },
    )
    made = _survey(monkeypatch, script, [SOFTWARE, enc], [SOFTWARE, dec], cpus=12)
    advice = made.recommendation
    assert advice.decoders == () and advice.prefer_codecs == ()
    assert advice.encoder == enc
    assert {q.decoder for q in advice.qualified} == {SOFTWARE}


def test_the_system_encoder_is_not_tried_where_pyav_s_own_works(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    script = _Script(
        encodes={(NVENC_H264, 720): 300.0, (NVENC_H264, 1080): 170.0},
        pipelines={(NVENC_H264, SOFTWARE, 1080, 60): (2.5, 1.0)},
    )
    encoders = [SOFTWARE, NVENC_H264, f"ffmpeg:{NVENC_H264}"]
    _ = _survey(monkeypatch, script, encoders, [SOFTWARE], cpus=12)
    assert all(not j.encoder.startswith("ffmpeg:") for j in script.asked)


def test_an_encoder_refusing_one_size_is_still_timed_at_the_next(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    script = _Script(
        encodes={(V4L2_H264, 1080): 75.0},
        refused=frozenset({(V4L2_H264, 720)}),
        pipelines={},
    )
    _ = _survey(monkeypatch, script, [SOFTWARE, V4L2_H264], [SOFTWARE], cpus=4)
    sizes = [
        j.height for j in script.asked if j.kind == "encode" and j.encoder == V4L2_H264
    ]
    assert sizes == [720, 1080]


def test_an_encoder_failing_for_good_is_not_timed_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    script = _Script(encodes={}, pipelines={})
    _ = _survey(monkeypatch, script, [SOFTWARE, NVENC_H264], [SOFTWARE], cpus=4)
    sizes = [
        j.height for j in script.asked if j.kind == "encode" and j.encoder == NVENC_H264
    ]
    assert sizes == [720]


def test_nothing_keeping_up_leaves_software_at_the_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    script = _Script(encodes={(SOFTWARE, 720): 30.0}, pipelines={})
    made = _survey(monkeypatch, script, [SOFTWARE], [SOFTWARE], cpus=4)
    advice = made.recommendation
    assert (advice.encoder, advice.qualified) == (SOFTWARE, ())
    assert "480p30" in advice.rationale[0]
    assert advice.best(60) is None


def test_a_cpu_short_of_time_at_720p30_gets_the_cheap_scaler(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    slow = _Script(
        encodes={(SOFTWARE, 720): 60.0},
        pipelines={(SOFTWARE, SOFTWARE, 720, 30): (1.5, 3.9)},
    )
    made = _survey(monkeypatch, slow, [SOFTWARE], [SOFTWARE], cpus=4)
    assert made.recommendation.scale == "fast_bilinear"
    assert made.recommendation.acceleration().scale == "fast_bilinear"
    quick = _Script(
        encodes={(SOFTWARE, 720): 60.0},
        pipelines={(SOFTWARE, SOFTWARE, 720, 30): (2.5, 1.0)},
    )
    made = _survey(monkeypatch, quick, [SOFTWARE], [SOFTWARE], cpus=4)
    assert made.recommendation.scale == "bicubic"
