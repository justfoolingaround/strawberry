"""Constants of strawberry_remote.core.playback."""

DECODERS = {"H264": "h264", "H265": "hevc", "VP8": "vp8", "VP9": "vp9", "AV1": "av1"}

START_CODE = b"\x00\x00\x00\x01"

DEFAULT_FPS = 4.0

DEFAULT_WIDTH = 480

BACKLOG = 90

THREAD_JOIN_SECONDS = 2.0

OPUS_SILENCE = b"\xf8\xff\xfe"

AUDIO_INTERVAL = 0.02

SILENT = object()

MIN_SLEEP = 0.0005

WATCHED_SLEEP_SECONDS = 0.1
"""A wait for a frame's moment is slept in steps of this, looking for stop, restart
and pause between (a timestamp jumped ahead must not hold a skipped sender)."""

STOPPED_EPOCH = -1
"""The epoch the first-frame gate is moved to on stop, so its waiters let go."""

RECOVERED_SECONDS = 10.0
"""Seconds of sending without a failure after which a source counts as recovered
(a corrupt stretch that plays a little, then fails, must not retry for ever)."""

GIVE_UP_FAILURES = 5
"""Failures in a row, with nothing sent between, before a track gives up on a
source that does not repeat (it ends as failed rather than retry forever)."""

STREAMER = "streamer"
