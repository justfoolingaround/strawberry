"""Send-path bugs that a passing packetizer test could not see.

Each of these produced a stream that looked fine in isolation and was broken
on the wire.

1. IVF framing. VPx/AV1 sources are IVF containers; the source injected the
   32 byte file header and a 12 byte per-frame header into the frame stream
   and nothing stripped them on the send path. Every frame reached the
   decoder with 12 bytes of junk in front of it - which is why VP9 "worked"
   but looked abysmal.

2. Encoder options. The codec tables' settings never reached libav, and the
   rate control was an average bitrate instead of a quantizer.

3. Pacing. A stalled sender dumped its backlog at once instead of keeping the
   rate.

(The MTU and transport-cc bugs of the same family are pinned in
`test_packetizers.py` and `test_wire.py`.)
"""

import threading
import time
from itertools import pairwise
from pathlib import Path
from types import SimpleNamespace

import pytest

from strawberry_remote.core.media.codecs.specs import VIDEO_CODECS
from strawberry_remote.core.media.encode.video import encoder_options
from strawberry_remote.core.media.source import PyAVSource, buffer
from strawberry_remote.core.media.source.buffer import FrameBuffer
from strawberry_remote.core.media.source.constants import RATE_WINDOW_SECONDS
from strawberry_remote.core.playback import Timeline
from tests.support.legacy_track import invoke_source_stream

ENCODE_PROBE = Path(__file__).parent / "fixtures" / "encode_probe.mp4"


@pytest.mark.parametrize("codec", ["VP8", "VP9", "AV1"])
def test_source_hands_out_bare_frames(codec):
    """End to end through PyAVSource, on a real encode, so it would catch the
    source re-introducing IVF framing."""
    source = PyAVSource(
        str(ENCODE_PROBE),
        codec=codec,
        width=320,
        height=180,
        framerate=30,
        bitrate=800_000,
    )
    try:
        unit = next(iter(source.video.iter_packets()))
    finally:
        source.close()
    raw = unit if isinstance(unit, bytes) else b"".join(unit)
    assert raw, "empty frame"
    assert raw[:4] != b"DKIF", "the frame begins with the IVF file header"
    size = int.from_bytes(raw[:4], "little")
    assert size != len(raw) - 12 or len(raw) <= 12, "a 12 byte IVF size/pts prefix"


ENCODER_ARGS = {
    "VP8": {"deadline": "realtime", "cpu-used": "12", "lag-in-frames": "0"},
    "VP9": {
        "deadline": "realtime",
        "cpu-used": "8",
        "lag-in-frames": "0",
        "row-mt": "1",
    },
    "AV1": {"preset": "12"},
    "H264": {"preset": "veryfast", "bf": "0"},
    "H265": {"preset": "ultrafast", "bf": "0"},
}


@pytest.mark.parametrize("name", ENCODER_ARGS)
def test_encoder_args_reach_the_encoder(name):
    """The codec tables' encoder_args must survive into the encoder options.

    `_pairs` strips the leading dash while parsing, so the allow-list has to
    be spelled without one. It was spelled with one, `name in known` never
    matched, and every codec silently encoded with libav's defaults instead
    of the settings the table asks for - VP9 ran at 5 f/s instead of 40,
    because `cpu-used 0` and `lag-in-frames 25` were in force.
    """
    options = encoder_options(VIDEO_CODECS[name], None, None)
    assert {key: options.get(key) for key in ENCODER_ARGS[name]} == ENCODER_ARGS[name]


@pytest.mark.parametrize("name", ["VP8", "VP9", "H264"])
def test_constant_quality_replaces_the_bitrate_target(name):
    """The rate control is a quantizer and a buffer, not an average size.

    Rate control to an average bitrate lets a key frame be as large as it
    likes: measured in VBR at 8 Mbps, the biggest frame was 406 KB against a
    33 KB frame budget, a 12x overrun that cannot be sent inside its own
    interval. `b: 0` is the encoder-private spelling that selects constant
    quality; `-b:v` is a CLI flag and libav drops it silently. VP8 cannot
    run constant quality and needs a real target, in bps.
    """
    codec = VIDEO_CODECS[name]
    options = encoder_options(codec, None, None, bitrate=8_000_000, fps=30)
    assert "b:v" not in options, "'b:v' is a CLI flag: libav drops it silently"
    assert codec.quality, "no quality profile at all"
    if name == "VP8":
        assert options.get("b") == "8000000"
        assert options.get("crf"), "VP8's quality knob does nothing without it"
    else:
        assert options.get("b") == "0"


@pytest.mark.parametrize("name", VIDEO_CODECS)
def test_every_codec_has_a_real_three_step_ladder(name):
    """Profiles must exist, resolve, and not confuse kbps with bps.

    `b` is avcodec's bit_rate in *bits per second*, while every other
    placeholder in a profile is in kbps. Writing `b: "{bitrate_kbps}"` asks for
    8 kbps instead of 8 Mbps, and libvpx responds by ignoring the quality knob
    entirely - VP8 measured 1520 kbps and 38.3 dB instead of 5749 and 45.7.
    """
    codec = VIDEO_CODECS[name]
    opts = {
        p: encoder_options(codec, bitrate=8_000_000, fps=60, profile=p)
        for p in ("high", "balanced", "fast")
    }
    assert set(codec.profiles) >= {"high", "fast"}, sorted(codec.profiles)
    assert encoder_options(codec, bitrate=8_000_000, fps=60) == opts["balanced"]
    for profile, options in opts.items():
        target = options.get("b")
        if target and target != "0":
            assert int(target) >= 100_000, f"{profile}: b={target} looks like kbps"
    assert len({tuple(sorted(o.items())) for o in opts.values()}) >= 2


def test_the_fill_rate_forgets_what_was_made_before_its_window(monkeypatch):
    """A producer that has run longer than the window reports its recent rate,
    not an average since the start (a slow encode used to look fast forever)."""
    now = [100.0]
    monkeypatch.setattr(buffer, "time", SimpleNamespace(monotonic=lambda: now[0]))
    frames = FrameBuffer[bytes](rate=30, ahead=1000)
    for _ in range(4):
        frames.put(None, bytes(1000))
        now[0] += RATE_WINDOW_SECONDS / 2
    assert len(frames._made) < 4, "samples older than the window were kept"
    # kept: the samples at 101.5, 103 and 104.5 s; now is 106 s
    assert frames.fill_rate() == pytest.approx(2000 / 4.5)


@pytest.mark.real_time
def test_a_stalled_sender_never_free_runs_its_backlog():
    """A stalled sender must keep the rate, not dump its backlog at once.

    The gate holds a sender's first frame until its peers have theirs, so
    every sender is behind schedule the moment it starts. Sleeping
    `max(0, delay)` there sends the whole backlog with no pacing at all, which
    is what made audio arrive "all at once".
    """
    interval = 0.02
    stall = 0.6  # past the 500 ms the lag tracker tolerates before it drops a backlog
    packets = 61

    class Stalling:
        """A source, in the shape `invoke_source_stream` asks for."""

        def iter_packets(self):
            yield 0
            time.sleep(stall)
            yield from range(packets - 1)

        def reader(self, media):
            return self, self

        def release(self, source):
            pass

    sent: list[float] = []
    stop = threading.Event()
    done = threading.Event()

    def record(_conn, _packet):
        sent.append(time.perf_counter())
        if len(sent) == packets:
            done.set()

    worker = threading.Thread(
        target=invoke_source_stream,
        args=(
            Stalling(),
            None,
            "video",
            record,
            interval,
            None,
            Timeline(),
            None,
            stop,
        ),
        daemon=True,
    )
    worker.start()
    assert done.wait(timeout=10), f"only {len(sent)} packets sent"
    stop.set()

    gaps = [later - earlier for earlier, later in pairwise(sent)]
    bursts = [gap for gap in gaps if gap < interval / 4]
    assert len(bursts) <= 1, (
        f"{len(bursts)} of {len(gaps)} packets went out faster than a quarter "
        f"interval (fastest {min(gaps) * 1000:.2f}ms vs {interval * 1000:.0f}ms)"
    )
