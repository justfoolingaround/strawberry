"""Constants of strawberry_remote.core.media.source."""

HARD_LIMIT_FACTOR = 4

WAKE_SECONDS = 0.25

RATE_WINDOW_SECONDS = 3.0

CONTAINER_OPTIONS: dict[str, str] = {
    "user_agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) " + "AppleWebKit/537.36",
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

REMUX_BITRATE_TOLERANCE = 1.0
"""How far over the stream's bitrate a source may average and still pass through:
the pacing allows peaks above that, never a lasting excess, or the queue grows."""

PASSABLE_PIXEL_FORMATS = frozenset({"yuv420p", "yuvj420p"})
"""Picture formats a viewer's decoder takes as they are: 8-bit 4:2:0."""

SNAP_SEARCH_PACKETS = 600
"""Packets read after a seek looking for the key frame a pass-through starts on."""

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

PLANAR_420 = "yuv420p"
"""The picture layout every encoder here is fed."""

FULL_RANGE = 2
"""AVCOL_RANGE_JPEG: full-range luma, which must be squeezed to TV range."""

NETWORK_SCHEMES = frozenset(
    {"http", "https", "tcp", "tls", "udp", "rtp", "rtsp", "rtmp", "rtmps", "srt", "ftp"}
)
"""Addresses read over a network, which get deadlines; files and devices do not."""

NETWORK_OPEN_SECONDS = 90.0
"""Longest a network source may take to connect and show its streams: past the
stream proxy's default 60 s ad-break hold, and a torrent's first pieces."""

NETWORK_READ_SECONDS = 90.0
"""Longest a network source may go without delivering a packet (the same hold)."""

MICROSECONDS = 1_000_000
"""Microseconds in a second: ffmpeg's `rw_timeout` is given in them."""

REMUX_RATE_TOLERANCE = 1.05
"""A source this much faster than the planned rate is still passed through;
faster than that, frames must be left out, which only a re-encode can do."""

CADENCE_SLACK = 0.25
"""How early, in output intervals, a decoded frame may be and still be kept."""

CADENCE_RESET_SECONDS = 1.0
"""A jump in timestamps further than this restarts the frame cadence."""

DROP_GRID_SLACK = 0.25
"""How far off the input grid, in input pictures, a picture still counts as on it."""

DROP_RATIO_SLACK = 0.01
"""How close a rate cut must be to a whole number (59.94 to 29.97 is 2)."""

H264_SLICE_TYPES = frozenset({1, 5})
"""NAL unit types of H.264 coded slices (non-IDR and IDR)."""

H264_DISPOSABLE_TYPES = frozenset({1, 6, 9, 12})
"""NAL types a packet left undecoded may hold: slices, SEI, delimiters, filler."""

RESOLVE_ATTEMPTS = 3
"""Look up a link, prove it opens, and if it does not, look up again: this often."""

RESOLVE_RETRY_SECONDS = 3.0
"""How long to wait between those lookups."""

AVCC_VERSION = 1
"""First byte of an MP4-style (avcC) H.264 header, whose NALs are length-prefixed."""

SLATE_DRAW_SHARE = 0.5
"""The most of a frame's time the slate may spend drawing; past it, it redraws less."""
