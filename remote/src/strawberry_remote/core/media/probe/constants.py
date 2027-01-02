"""Constants of strawberry_remote.core.media.probe."""

import re

from strawberry_remote.core.media.probe.models import PlanPoint, Reason

PROBE_SECONDS = 3
"""Length of each synthetic clip, and of each timed run."""

JOB_TIMEOUT_SECONDS = 90.0
"""A probe still running after this is stuck (a hung driver) and is killed."""

KILL_WAIT_SECONDS = 5.0
"""How long a killed probe gets to be reaped before it is left behind."""

REALTIME_CAP = 3.0
"""Pipeline probes read at the source's read-ahead speed, so this is their ceiling."""

HEADROOM = 1.25
"""A plan qualifies only with this much to spare over real time."""

DECODER_SAVING_CORES = 0.5
"""A hardware decoder is chosen only when it saves at least this much CPU..."""

DECODER_SAVING_SHARE = 0.1
"""...and this share of the machine's cores: half a core matters on a Pi, not on 12."""

PLAN_POINTS: tuple[tuple[int, int, int], ...] = (
    (1920, 1080, 60),
    (1920, 1080, 30),
    (1280, 720, 60),
    (1280, 720, 30),
    (854, 480, 30),
)
"""Sizes and rates a device is qualified for, best first."""

ENCODE_SIZES: tuple[tuple[int, int], ...] = ((1280, 720), (1920, 1080))
"""Sizes each encoder is timed at on its own."""

PROBE_BITRATES = {720: 3_500_000, 1080: 6_000_000, 480: 1_500_000}
"""Bitrate by height, as the quality plan would pick."""

WORKER_MODULE = "strawberry_remote.core.media.probe.work"
"""The module a probe child runs."""

FIXTURE_NAME = "clip-{w}x{h}-{fps}.mp4"
"""File name of one synthetic clip inside the probe's scratch directory."""

FIXTURE_PRESET = "superfast"
"""Fast to make, yet CABAC-coded like real sources; ultrafast decodes too cheaply."""

FIXTURE_NOISE = "alls=12:allf=t+u"
"""Moving grain: real detail for the encoder and the decoder to chew on."""

FIXTURE_BITS_PER_PIXEL = 0.072
"""Bits per pixel per picture, about what YouTube spends on 1080p60 H.264."""

FIXTURE_B_FRAMES = "2"
"""B-frames as real sources have them: they also keep the probe from remuxing."""

SURVEY_VERSION = 1
"""Bumped when probes change enough that older surveys should be redone."""

PAIRS_PER_POINT = 4
"""At most this many decoder and encoder pairs are timed per plan point."""

TRANSITION_POINTS = 4
"""Smaller points the largest clip is tried at, when it cannot be sent whole."""

SLOW_SOFTWARE_REALTIME = 2.0
"""Below this, software 720p30 is short of CPU and the cheap scaler is chosen."""

H264_SOURCE_CODECS = ("avc1",)
"""yt-dlp's name for H.264, the one input the hardware decoders here take."""

NVENC_API = re.compile(r"Required:\s*([\d.]+)\s*Found:\s*([\d.]+)")
"""NVENC's complaint about the driver's API version: needed, then found."""

NVENC_DRIVER = re.compile(r"minimum required Nvidia driver for nvenc is (\S+)")
"""NVENC's complaint naming the driver it needs."""

PRIVATE_TEXT = re.compile(r"(/[\w.@~-]+)+|0x[0-9a-fA-F]+")
"""Paths and addresses, which say where things are and never why they failed."""

SCRUBBED_LENGTH = 200
"""The most of a complaint kept to show a person."""

DISTINCT_PICTURES = 30
"""Different pictures an encoder probe holds; they repeat to fill the run."""

PIPELINE_SLACK_PICTURES = 3
"""A decode or pipeline probe may lose this many pictures (before the first it
can show)."""

PROBE_FPS = 60
"""Encoders are timed at this rate: the most a stream asks of them."""

SCALER_POINT = PlanPoint(width=1280, height=720, fps=30)
"""Where the software path's speed decides between a fine and a cheap scaler."""

REASON_RULES: tuple[tuple[tuple[str, ...], Reason], ...] = (
    (
        ("MFX session", "mfx session", "Error initializing an MFX"),
        Reason(
            code="runtime_missing",
            explanation="the Quick Sync runtime did not start; Intel chips up to "
            + "10th gen need the legacy Media SDK runtime",
            remedy="install the Intel Media SDK runtime (Debian/Ubuntu: libmfx1)",
        ),
    ),
    (
        ("Cannot load libcuda", "Cannot load libnvidia-encode", "CUDA_ERROR_NO_DEVICE"),
        Reason(
            code="runtime_missing",
            explanation="no usable NVIDIA driver was found",
            remedy="install the NVIDIA driver",
        ),
    ),
    (
        ("Permission denied",),
        Reason(
            code="permission",
            explanation="the device exists but this user may not open it",
            remedy="add the user to the video and render groups, then log in again",
        ),
    ),
    (
        (
            "Could not find a valid device",
            "No such device",
            "No such file or directory",
        ),
        Reason(code="device_missing", explanation="this machine has no such device"),
    ),
    (
        ("VIDIOC_STREAMON", "No such process"),
        Reason(
            code="refused", explanation="the device refused this picture size or rate"
        ),
    ),
    (
        ("Unknown encoder", "Unknown decoder", "UnknownCodec", "codec not found"),
        Reason(code="unavailable", explanation="this FFmpeg build does not include it"),
    ),
)
