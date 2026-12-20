"""Constants of strawberry.core.media.source."""

HARD_LIMIT_FACTOR = 4

WAKE_SECONDS = 0.25

RATE_WINDOW_SECONDS = 3.0

CONTAINER_OPTIONS: dict[str, str] = {
    "user_agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) " + "AppleWebKit/537.36",
    "tls_verify": "0",
    "live_start_index": "-2",
}
"""`live_start_index`: an HLS live stream is joined two segments from its end, where
ffmpeg's own default is three, so what viewers see is closer to now."""

ANNEX_B_START = b"\x00\x00\x00\x01"

ANNEXB_FILTER = {
    "h264": "h264_mp4toannexb",
    "hevc": "hevc_mp4toannexb",
}

OPUS_RATE = 48000

OPUS_FRAME_SIZE = 960

OPUS_LAYOUT = "stereo"

OPUS_BITRATE = 128_000

OPUS_PACKETS_PER_SECOND = OPUS_RATE // OPUS_FRAME_SIZE

OPUS_FRAME_SECONDS = OPUS_FRAME_SIZE / OPUS_RATE

QUEUE_SECONDS = 1.0

READ_AHEAD_SECONDS = 20.0

KEEP_BEHIND_SECONDS = 10.0

READ_AHEAD_SPEED = 3.0

REMUX_BITRATE_TOLERANCE = 1.5

SNAP_SECONDS = 1.5

PENDING_WAIT_SECONDS = 3.0

HIGH_BITRATE_MIN_HEIGHT = 721

HIGH_BITRATE_MIN_FPS = 31

START_SLACK_SECONDS = 0.021

TIME_EPSILON_SECONDS = 0.001

WAIT_TICK_SECONDS = 0.05

SOURCE_JOIN_SECONDS = 5.0

DEFAULT_MAX_HEIGHT = 1080

NTSC_DENOMINATOR_LIMIT = 1001

LOAD_WINDOW_SECONDS = 1.0
"""How much source time is measured before the share of frames skipped is adjusted."""

LOAD_TARGET = 0.85
"""The share of real time the encoder should be busy, once it has frames to spare."""

LOAD_HIGH = 0.95
"""Busier than this, more frames are skipped."""

LOAD_LOW = 0.75
"""Less busy than this, skipped frames are given back."""

LOAD_GAIN = 0.5
"""How much of the distance from the target is corrected in one window."""

LOAD_MAX_SKIPPED = 0.75
"""Never skip more than this share of frames: below it the picture is a slideshow."""

SHARED_CLOCK_SECONDS = 30.0
"""A separate sound file that starts further than this from its picture is on a
clock of its own, and is timed from its own start."""
