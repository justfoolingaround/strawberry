"""Constants of strawberry.core.playback."""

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

RECOVERED_AFTER = 30

STREAMER = "streamer"
