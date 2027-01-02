"""Run from repository root using .venv/bin/python. No hardware or network.

The Python it imports left the repository when Straw Player took over: run it in a
checkout of commit 9754ebf. The JSON beside it is what the Rust tests read."""

import json
from fractions import Fraction
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from av import VideoFrame

from strawberry.core.media.accel.backend import EncoderRequest
from strawberry.core.media.accel.decoders import PacedDecoder
from strawberry.core.media.accel.encoders import hardware_setup
from strawberry.core.media.accel.external import system_args
from strawberry.core.media.accel.headers import ParameterSets
from strawberry.core.media.codecs.specs import VIDEO_CODECS
from strawberry.core.media.encode.video import encoder_options, packetizer_input
from strawberry.core.media.source.buffer import FrameBuffer
from strawberry.core.media.source.cadence import Cadence
from strawberry.core.media.source.dropahead import DropAhead
from strawberry.core.media.source.fit import Fitter
from strawberry.core.media.source.passthrough import passes_through
from strawberry.core.media.source.pyav_source import PyAVSource
from strawberry.core.playback.clock.timeline import Timeline

vectors = {}
cadence = []
for n, d, rate, count in [
    (60, 1, 30, 8),
    (50, 1, 30, 10),
    (24, 1, 30, 24),
    (60000, 1001, 30, 1200),
    (30000, 1001, 24, 10),
]:
    state = Cadence(rate)
    keep = "".join("K" if state.keep(i * d / n) else "D" for i in range(count))
    cadence.append([n, d, rate, keep])
vectors["cadence"] = cadence
vectors["options"] = [
    [name, quality, b, f, encoder_options(codec, bitrate=b, fps=f, profile=quality)]
    for name, codec in VIDEO_CODECS.items()
    for quality, b, f in [
        ("balanced", 8000000, 30),
        ("balanced", 6000000, 60),
        ("fast", 4000000, 24),
        ("high", 8000000, 30),
        ("balanced", 3500999, 30),
        ("unknown", 0, 0),
    ]
]
req = EncoderRequest(VIDEO_CODECS["H264"], 1920, 1080, 60, Fraction(1, 90000), 6000000)
devices = ["h264_nvenc", "h264_qsv"]
vectors["hardware"] = {
    n: hardware_setup(n, req).model_dump() for n in devices + ["h264_v4l2m2m"]
}
vectors["external"] = {n: system_args(n, req) for n in devices}

pictures = []
for name, packets in [
    ("H264", [[7, 8], [5], [1], [9, 8, 5]]),
    ("H265", [[32, 33, 34], [19]]),
]:
    codec = VIDEO_CODECS[name]
    cache = ParameterSets(codec.nal)
    for i, kinds in enumerate(packets):
        packet = b"".join(
            b"\0\0\1" + bytes([t << codec.nal.shift, i + 1]) for t in kinds
        )
        shaped = cache.shape(packetizer_input(codec, packet))
        pictures.append([name, list(packet), [list(n) for n in shaped or []]])
vectors["pictures"] = pictures
vectors["pass"] = [
    [c, b, r, budget, fmt, passes_through(c, b, r, "H264", budget, fmt)]
    for c, b, r, budget, fmt in [
        ("h264", False, 4000000, 4000000, "yuv420p"),
        ("avc1", False, 4000000, 4000000, "yuvj420p"),
        ("vp9", False, 1, 2, "yuv420p"),
        ("h264", True, 1, 2, "yuv420p"),
        ("h264", False, 1, 0, "yuv420p"),
        ("h264", False, 1, 2, None),
        ("h264", False, 1, 2, "yuv420p10le"),
        ("h264", False, 0, 2, "yuv420p"),
        ("h264", False, 4000001, 4000000, "yuv420p"),
    ]
]
vectors["slots"] = []
for slots in [[1, 2, 3, 4], [3, 1, 2, 3], [1.25], [1.26]]:
    drop = DropAhead(Fraction(60), Fraction(30), 4)
    drop.kept(0)
    vectors["slots"].append(
        [slots, [drop.skip(s / 60, bytes.fromhex("0000000301aabb")) for s in slots]]
    )
buf = FrameBuffer(rate=2, ahead=1, drop_oldest=True)
for i in range(4):
    buf.put(i, bytes([i]))
vectors["live"] = [buf.get().pts, buf.get().pts, buf.dropped]
with patch("time.perf_counter", side_effect=[100.0, 105.0]):
    clock = Timeline()
    clock.offer(12.0)
    clock.offer(12.25)
    clock.begin_run()
    vectors["clock"] = [
        clock.run_start,
        clock.run_base,
        clock.due(clock.run_start),
        clock.due(clock.run_start + 0.25),
    ]

# Measure the visible rectangle on a constant-luma image. Chroma alignment
# of odd extents belongs to the filter and is tested separately in Rust.
vectors["rectangles"] = []
for width, height in [
    (1920, 1088),
    (1440, 1080),
    (640, 480),
    (1280, 600),
    (3840, 1600),
]:
    display = (1920, 1080) if height == 1088 else None
    for x, y in [(1280, 720), (1920, 1080)]:
        if width == 3840 and y == 720:
            continue
        frame = VideoFrame(width, height, "yuv420p")
        frame.time_base = Fraction(1, 30)
        frame.pts = 1
        frame.color_range = 1
        for plane in frame.planes:
            plane.update(bytes([128]) * plane.buffer_size)
        out = Fitter(x, y, display=display)(frame)
        luma = out.planes[0]
        pixels = bytes(luma)
        stride = luma.line_size
        row = pixels[stride * (y // 2) : stride * (y // 2) + x]
        col = pixels[x // 2 : stride * y : stride]
        left = row.index(128)
        top = col.index(128)
        vectors["rectangles"].append(
            [
                [width, height],
                [x, y],
                display,
                [row.count(128), col.count(128), left, top],
            ]
        )

vectors["decoded"] = []
for times, raw, discard in [
    ([100, 200, 300], [102], []),
    ([-768, -512, -256, 0], [999232, 999488, 999744, 1000000], [-768, -512, -256]),
]:
    decoder = PacedDecoder(SimpleNamespace(decode=lambda packet: []))
    for pts in times:
        decoder.decode(SimpleNamespace(pts=pts, is_discard=pts in discard))
    decoder._decoder = SimpleNamespace(
        decode=lambda packet: [SimpleNamespace(pts=t) for t in raw]
    )
    returned = decoder.decode(None)
    vectors["decoded"].append(
        [
            times,
            raw,
            discard,
            [f.pts for f in returned],
            decoder._waiting,
            decoder._offset or 0,
        ]
    )
vectors["opus"] = [
    PyAVSource._audio_pts(SimpleNamespace(_audio_t0=2.125), i) for i in range(4)
]
Path(__file__).with_name("media.json").write_text(json.dumps(vectors, indent=2) + "\n")
