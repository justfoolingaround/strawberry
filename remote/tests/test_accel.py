"""Hardware encoders and decoders: their settings, their fallbacks, and the
system ffmpeg encoder (driven here by a stand-in program, not a real ffmpeg)."""

from __future__ import annotations

import fractions
import sys
import time
from pathlib import Path

import pytest
from av import VideoCodecContext, VideoFrame

from strawberry_remote.core.media.accel import (
    SOFTWARE,
    Acceleration,
    EncoderFailed,
    EncoderRequest,
    PacedDecoder,
    ParameterSets,
    choose,
    decoders,
    external,
    hardware_setup,
    open_encoder,
)
from strawberry_remote.core.media.accel.constants import (
    NVENC_H264,
    QSV_H264,
    V4L2_H264,
    V4L2_IN_FLIGHT,
)
from strawberry_remote.core.media.codecs.specs import VIDEO_CODECS
from strawberry_remote.core.media.containers.annexb import NalPacketIterator
from strawberry_remote.core.media.probe.survey import candidates
from strawberry_remote.core.media.source import pyav_source
from strawberry_remote.core.media.source.pyav_source import PyAVSource
from strawberry_remote.core.media.source.slate import SlateSource, blank
from strawberry_remote.core.media.source.source import VideoPlan

H264 = VIDEO_CODECS["H264"]
SPEC = H264.nal
assert SPEC is not None

AUD, SPS, PPS = b"\x09\x10", b"\x67\x42\xc0\x1f", b"\x68\xce\x3c\x80"
IDR, P_SLICE = b"\x65\x88\x84", b"\x41\x9a\x02"


def _request(
    width: int = 1920, height: int = 1080, fps: int = 60, codec: str = "H264"
) -> EncoderRequest:
    return EncoderRequest(
        VIDEO_CODECS[codec],
        width=width,
        height=height,
        framerate=fps,
        time_base=fractions.Fraction(1, fps),
        bitrate=6_000_000,
    )


# -- Annex B access units ------------------------------------------------------


def test_the_last_nal_unit_of_a_stream_is_kept_at_its_end() -> None:
    """The bug this catches: the last picture of a piped stream lost its slice,
    because nothing after it ended it and the end did not either."""
    stream = b"".join(b"\x00\x00\x01" + n for n in (AUD, SPS, PPS, IDR, AUD, P_SLICE))
    units = NalPacketIterator(SPEC)
    got = [*units.iter_access_units(stream[:9]), *units.iter_access_units(stream[9:])]
    got += [*units.iter_access_units(b"")]
    assert got == [[AUD, SPS, PPS, IDR], [AUD, P_SLICE]]


# -- parameter sets --------------------------------------------------------------


def test_sets_sent_alone_come_back_in_front_of_each_key_frame() -> None:
    sets = ParameterSets(SPEC)
    assert sets.shape([AUD, SPS, PPS]) is None, "a header-only packet is no picture"
    assert sets.shape([AUD, IDR]) == [AUD, SPS, PPS, IDR]
    assert sets.shape([AUD, P_SLICE]) == [AUD, P_SLICE]
    assert sets.shape([IDR]) == [SPS, PPS, IDR]


def test_a_key_frame_that_carries_its_sets_is_left_alone() -> None:
    sets = ParameterSets(SPEC)
    assert sets.shape([AUD, SPS, PPS, IDR]) == [AUD, SPS, PPS, IDR]
    assert sets.shape([AUD, IDR]) == [AUD, SPS, PPS, IDR]


# -- hardware settings -----------------------------------------------------------


def test_the_videocore_is_told_30_fps_above_720p_with_the_bitrate_to_match() -> None:
    """It refuses 1080p60 at its level limit yet encodes faster than that: each
    picture must still get its share of the real rate's bits."""
    setup = hardware_setup(V4L2_H264, _request(1920, 1080, 60))
    assert setup.declared_fps == 30
    assert setup.bit_rate == 3_000_000
    assert setup.options["num_capture_buffers"] == "32"


def test_the_videocore_is_told_the_real_rate_at_720p() -> None:
    setup = hardware_setup(V4L2_H264, _request(1280, 720, 60))
    assert (setup.declared_fps, setup.bit_rate) == (60, 6_000_000)


@pytest.mark.parametrize(
    ("name", "idr"), [(NVENC_H264, "forced-idr"), (QSV_H264, "forced_idr")]
)
def test_gpu_encoders_are_low_latency_with_a_capped_rate(name: str, idr: str) -> None:
    request = _request()
    setup = hardware_setup(name, request)
    assert setup.options[idr] == "1"
    assert setup.options["profile"] == "baseline"
    assert setup.max_bit_rate == request.peak > request.bitrate
    assert setup.buffer_bits == request.buffer_bits


def test_an_unknown_hardware_encoder_is_refused() -> None:
    with pytest.raises(ValueError, match="no hardware setup"):
        _ = hardware_setup("h264_amf", _request())


# -- falling back ----------------------------------------------------------------


def test_an_encoder_that_does_not_open_falls_back_to_software(
    monkeypatch: pytest.MonkeyPatch, logs
) -> None:
    def refuse(request: EncoderRequest, name: str) -> choose.OpenedEncoder:
        raise OSError("no such device")

    monkeypatch.setattr(choose, "open_named", refuse)
    opened = open_encoder(_request(320, 240, 30), NVENC_H264)
    assert (opened.name, opened.hardware) == ("libx264", False)
    assert any("did not open" in line for line in logs.messages)


@pytest.mark.parametrize("codec", ["VP8", "H265"])
def test_an_h264_encoder_is_never_used_for_another_codec(
    codec: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[str] = []

    def record(request: EncoderRequest, name: str) -> choose.OpenedEncoder:
        asked.append(name)
        raise OSError("not expected to be asked")

    monkeypatch.setattr(choose, "open_named", record)
    opened = open_encoder(_request(320, 240, 30, codec), NVENC_H264)
    assert opened.name == VIDEO_CODECS[codec].encoder
    assert not opened.hardware
    assert asked == [], "the hardware encoder was not even tried"


# -- the paced V4L2 decoder ------------------------------------------------------


class _Holding:
    """A decoder that keeps everything until told to let pictures out."""

    def __init__(self) -> None:
        self.out: list[VideoFrame] = []

    def decode(self, packet: object = None, /) -> list[VideoFrame]:
        out, self.out = self.out, []
        return out


class _Packet:
    def __init__(self, pts: int | None, discard: bool = False) -> None:
        self.pts, self.is_discard = pts, discard


def _frame(pts: int) -> VideoFrame:
    frame = VideoFrame(16, 16, "yuv420p")
    frame.pts = pts
    return frame


def test_the_v4l2_decoder_is_fed_no_faster_than_it_decodes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    naps: list[float] = []
    monkeypatch.setattr(decoders.time, "sleep", naps.append)
    paced = _paced(_Holding(), monkeypatch)
    for pts in range(V4L2_IN_FLIGHT + 3):
        _ = paced.decode(_Packet(pts))
    assert len(naps) == 2, "a nap for each packet past the limit, none before"
    assert all(0 < nap <= 0.05 for nap in naps)


def test_pictures_out_retire_everything_up_to_them(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    naps: list[float] = []
    monkeypatch.setattr(decoders.time, "sleep", naps.append)
    inner = _Holding()
    paced = _paced(inner, monkeypatch)
    for pts in range(V4L2_IN_FLIGHT * 3):
        # Pictures come out three behind; those before the first never show.
        if pts >= 3:
            inner.out = [_frame(pts - 3)]
        _ = paced.decode(_Packet(pts))
    assert naps == [], "a decoder keeping up is never held back"


WRAPPED = 65_970_698 - 13_824
"""How far off the Pi's V4L2 block handed back times, in 1/15360 ticks, for a
file starting at -0.9 s: 2^32 us less 0.9 s."""


def test_v4l2_pictures_get_their_packets_times_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The bug this catches: pictures came back 4294 s late, so the rate cut,
    seeking, the timestamps sent and this pacing itself all went wrong."""
    naps: list[float] = []
    monkeypatch.setattr(decoders.time, "sleep", naps.append)
    inner = _Holding()
    paced = _paced(inner, monkeypatch)
    given = [-13_824 + 256 * n for n in range(V4L2_IN_FLIGHT * 3)]
    shown: list[int | None] = []
    for index, pts in enumerate(given):
        if index >= 3:
            inner.out = [_frame(given[index - 3] + WRAPPED + (index % 2))]  # +1: us
        shown += [f.pts for f in paced.decode(_Packet(pts))]
    assert shown == given[: len(shown)] and len(shown) == len(given) - 3
    assert naps == [], "pictures retire what was given, so a decoder keeping up runs"


def test_v4l2_times_are_learned_again_when_they_shift(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    inner = _Holding()
    paced = _paced(inner, monkeypatch)
    shown: list[int | None] = []
    for pts in range(0, 2560, 256):
        shift = 1_000_000 if pts < 1280 else 5_000_000
        inner.out = [_frame(pts + shift)]
        shown += [f.pts for f in paced.decode(_Packet(pts))]
    assert shown == list(range(0, 2560, 256))


def test_v4l2_pictures_the_container_discards_are_not_shown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An MP4 cut from a longer video starts on an earlier key frame and says to
    discard the run-up; the V4L2 block showed those 0.9 s anyway."""
    inner = _Holding()
    paced = _paced(inner, monkeypatch)
    given = [-768, -512, -256, 0, 256, 512]
    shown: list[int | None] = []
    for pts in given:
        inner.out = [_frame(pts + WRAPPED)]
        shown += [f.pts for f in paced.decode(_Packet(pts, discard=pts < 0))]
    assert shown == [0, 256, 512]


def _paced(inner: _Holding, monkeypatch: pytest.MonkeyPatch) -> PacedDecoder:
    monkeypatch.setattr(decoders, "as_video_decoder", lambda context: inner)
    return PacedDecoder(VideoCodecContext.create("h264", "r"))


# -- the system ffmpeg encoder ---------------------------------------------------

_FAKE_FFMPEG = """\
#!{python}
# Stands in for ffmpeg: reads raw yuv420p pictures, writes one AUD-led access
# unit for each, a key frame every -g pictures; or misbehaves as told.
import os, sys, time
args = sys.argv[1:]
if "-encoders" in args:
    print(" V....D h264_nvenc           NVIDIA NVENC H.264 encoder")
    print(" A....D aac                  AAC")
    sys.exit(0)
mode = os.environ.get("FAKE_FFMPEG", "ok")
w, h = map(int, args[args.index("-s") + 1].split("x"))
gop = int(args[args.index("-g") + 1])
size = w * h * 3 // 2
out = sys.stdout.buffer
n = 0
while True:
    picture = sys.stdin.buffer.read(size)
    if len(picture) < size:
        if mode == "fail_end":
            sys.stderr.write("the device went away while finishing\\n")
            sys.exit(1)
        break
    if mode == "hang" or (mode == "deaf" and n == 1):
        time.sleep(60)
    if mode == "blind" and n == 2:
        time.sleep(0.2)  # the producer blocks writing the next picture
        out.flush()
        os.close(1)  # then its output ends, and it lives on reading no more
        time.sleep(15)
    if mode == "slow_start" and n == 0:
        time.sleep(1.0)
    if mode == "trickle" and n % 10:
        n += 1
        continue
    if mode == "mute":
        n += 1
        continue
    if mode == "die" and n == 3:
        sys.stderr.write("CUDA_ERROR_LAUNCH_FAILED: the GPU went away\\n")
        sys.exit(1)
    key = n % gop == 0
    units = [b"\\x09\\x10"] + ([{sps!r}, {pps!r}, {idr!r}] if key else [{p!r}])
    out.write(b"".join(b"\\x00\\x00\\x00\\x01" + u for u in units))
    out.flush()
    n += 1
"""


@pytest.fixture
def fake_ffmpeg(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    program = tmp_path / "ffmpeg"
    _ = program.write_text(
        _FAKE_FFMPEG.format(python=sys.executable, sps=SPS, pps=PPS, idr=IDR, p=P_SLICE)
    )
    program.chmod(0o755)
    monkeypatch.setattr(external.shutil, "which", lambda name: str(program))
    external.system_encoders.cache_clear()
    yield program
    external.system_encoders.cache_clear()


def _pictures(count: int, width: int = 64, height: int = 48) -> list[VideoFrame]:
    frames = []
    for index in range(count):
        frame = VideoFrame(width, height, "yuv420p")
        frame.pts = index * 10
        frames.append(frame)
    return frames


def test_the_system_ffmpeg_lists_its_video_encoders(fake_ffmpeg: Path) -> None:
    assert external.system_encoders() == frozenset({"h264_nvenc"})


def test_no_ffmpeg_means_no_system_encoders(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(external.shutil, "which", lambda name: None)
    external.system_encoders.cache_clear()
    assert external.system_encoders() == frozenset()
    external.system_encoders.cache_clear()


def test_the_system_encoder_is_asked_for_delimited_low_latency_pictures() -> None:
    args = external.system_args(NVENC_H264, _request(1280, 720, 60))
    joined = " ".join(args)
    assert "-bsf:v h264_metadata=aud=insert" in joined
    assert "-bf 0" in joined and "-g 60" in joined
    assert "-s 1280x720" in joined and "-zerolatency 1" in joined
    with pytest.raises(ValueError, match="no system ffmpeg setup"):
        _ = external.system_args("h264_amf", _request())


def test_every_picture_comes_out_in_order_with_its_time(fake_ffmpeg: Path) -> None:
    encoder = external.SystemEncoder(NVENC_H264, _request(64, 48, 4))
    made = []
    for frame in _pictures(10):
        made += encoder.encode(frame)
    made += encoder.encode(None)
    encoder.close()
    assert [p.pts for p in made] == [i * 10 for i in range(10)]
    assert [p.keyframe for p in made] == [i % 4 == 0 for i in range(10)]
    assert all(p.annex_b.startswith(b"\x00\x00\x01\x09") for p in made)
    nalus = [SPEC.type(n) for n in made[0].annex_b.split(b"\x00\x00\x01") if n]
    assert nalus == [9, 7, 8, 5], "the last unit is whole, not cut off"


def test_a_system_encoder_that_dies_says_why(
    fake_ffmpeg: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_FFMPEG", "die")
    encoder = external.SystemEncoder(NVENC_H264, _request(64, 48, 30))
    with pytest.raises(EncoderFailed, match="GPU went away"):
        for frame in _pictures(50):
            _ = encoder.encode(frame)
            time.sleep(0.01)
    encoder.close()


def test_a_hung_system_encoder_is_stopped_on_close(
    fake_ffmpeg: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_FFMPEG", "hang")
    encoder = external.SystemEncoder(NVENC_H264, _request(64, 48, 30))
    _ = encoder.encode(_pictures(1)[0])
    started = time.monotonic()
    encoder.close()
    assert time.monotonic() - started < 5
    assert encoder._child.poll() is not None


def _quick_watch(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(external, "SYSTEM_STALL_SECONDS", 0.5)
    monkeypatch.setattr(external, "SYSTEM_START_SECONDS", 0.5)
    monkeypatch.setattr(external, "SYSTEM_WATCH_SECONDS", 0.1)


@pytest.mark.parametrize("mode", ["deaf", "mute", "blind", "trickle"])
def test_a_system_encoder_that_stops_is_killed_and_says_so(
    fake_ffmpeg: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    """Deaf: it stops reading, so a write blocks. Mute: it reads but never answers.
    Blind: it closes its output and lives on, reading no more (the watchdog used to
    quit with its output). Trickle: a picture out now and then while the backlog
    grows. Each way the producer must get an error in bounded time, not hang."""
    monkeypatch.setenv("FAKE_FFMPEG", mode)
    _quick_watch(monkeypatch)
    encoder = external.SystemEncoder(NVENC_H264, _request(320, 240, 30))
    started = time.monotonic()
    with pytest.raises(EncoderFailed, match=r"stuck|waiting|output closed"):
        for frame in _pictures(500, 320, 240):
            _ = encoder.encode(frame)
            time.sleep(0.005)  # a producer at about its frame rate
    assert time.monotonic() - started < 10
    encoder.close()


def test_a_system_encoder_slow_to_start_is_given_time(
    fake_ffmpeg: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Opening the device can take a while: only after the first picture does
    the short limit apply."""
    monkeypatch.setenv("FAKE_FFMPEG", "slow_start")
    _quick_watch(monkeypatch)
    monkeypatch.setattr(external, "SYSTEM_START_SECONDS", 3.0)
    encoder = external.SystemEncoder(NVENC_H264, _request(64, 48, 30))
    made = []
    for frame in _pictures(60):
        made += encoder.encode(frame)
        time.sleep(0.03)
    made += encoder.encode(None)
    assert len(made) == 60


def test_a_system_encoder_waiting_on_a_full_buffer_is_not_killed(
    fake_ffmpeg: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The bug this catches: the encoder holds its last picture until the next
    arrives; while a full buffer kept us from giving it one, that picture aged,
    and the watchdog killed a healthy encoder."""
    monkeypatch.setenv("FAKE_FFMPEG", "ok")
    _quick_watch(monkeypatch)
    encoder = external.SystemEncoder(NVENC_H264, _request(64, 48, 30))
    made = []
    frames = _pictures(40)
    for frame in frames[:20]:
        made += encoder.encode(frame)
        time.sleep(0.01)
    time.sleep(external.SYSTEM_STALL_SECONDS * 3)  # the buffer is full: we wait
    for frame in frames[20:]:
        made += encoder.encode(frame)
        time.sleep(0.01)
    made += encoder.encode(None)
    assert len(made) == 40


def test_a_system_encoder_that_fails_finishing_says_so(
    fake_ffmpeg: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The end of the stream lost silently used to look like success."""
    monkeypatch.setenv("FAKE_FFMPEG", "fail_end")
    encoder = external.SystemEncoder(NVENC_H264, _request(64, 48, 30))
    for frame in _pictures(5):
        _ = encoder.encode(frame)
    with pytest.raises(EncoderFailed, match="exit 1"):
        _ = encoder.encode(None)
    encoder.close()


def test_a_source_carries_on_in_software_when_the_system_encoder_dies(
    fake_ffmpeg: Path, monkeypatch: pytest.MonkeyPatch, clip: Path, logs
) -> None:
    monkeypatch.setenv("FAKE_FFMPEG", "die")
    monkeypatch.setattr(pyav_source, "RealtimePacer", _NoPace)
    source = PyAVSource(
        str(clip),
        width=160,
        height=120,
        framerate=30,
        bitrate=500_000,
        accel=Acceleration(encoder=f"ffmpeg:{NVENC_H264}"),
    )
    with source:
        made = sum(1 for _ in source.stream_video_timed())
        assert source.encoder_name == "libx264"
    assert any("encoding in software from here" in line for line in logs.messages)
    assert made >= 80, "all but what the dead encoder held comes out"


class _NoPace:
    def __init__(self, *args: object, **kwargs: object) -> None:
        pass

    def tick(self, *args: object, **kwargs: object) -> None:
        pass


def test_the_survey_offers_the_system_s_encoders(fake_ffmpeg: Path) -> None:
    encoders, _ = candidates()
    assert encoders[0] == SOFTWARE
    assert f"ffmpeg:{NVENC_H264}" in encoders
    assert f"ffmpeg:{QSV_H264}" not in encoders, "only what the system has"


def test_system_names_are_told_apart() -> None:
    assert external.system_name("ffmpeg:h264_nvenc") == "h264_nvenc"
    assert external.system_name("h264_nvenc") is None


def test_the_slate_carries_on_in_software_when_its_encoder_dies(
    fake_ffmpeg: Path, monkeypatch: pytest.MonkeyPatch, logs
) -> None:
    monkeypatch.setenv("FAKE_FFMPEG", "die")
    plan = VideoPlan(width=64, height=48, fps=10, bitrate=200_000, bitrate_max=300_000)
    slate = SlateSource(
        lambda t, w, h: blank(w, h, (10, 20, 120)),
        plan,
        accel=Acceleration(encoder=f"ffmpeg:{NVENC_H264}"),
    )
    _ = slate.configure(H264)
    current, reader = slate.reader("video")
    seen = []
    for item in reader.iter_timed():
        seen.append(item)
        time.sleep(0.01)
        if len(seen) == 30:
            break
    slate.release(current)
    assert len(seen) == 30, "the slate kept going"
    assert any("drawing it in software" in line for line in logs.messages)
    nalus = [item.payload for item in seen if isinstance(item.payload, list)]
    # The stand-in's slices are 3 bytes; libx264's are longer.
    soft = [
        units
        for units in nalus
        if any(len(n) > 3 for n in units if n[0] & 0x1F in (1, 5))
    ]
    assert soft, "software pictures came out"
    types = {SPEC.type(n) for n in soft[0]}
    assert {7, 8, 5} <= types, "software starts on a key frame with its sets"
