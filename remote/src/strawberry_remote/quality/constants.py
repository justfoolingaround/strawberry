"""Constants of strawberry_remote.quality."""

from strawberry_remote.models import Mode

RESUME_SECONDS = 4.0

STARVED_AHEAD_SECONDS = 0.5

AUDIO_BYTES_PER_SECOND = 16_000

UNITS = ("B", "KiB", "MiB", "GiB")

MODES: tuple[Mode, ...] = ("go_live", "camera", "audio")

PROFILES = ("high", "balanced", "fast")

RESOLUTIONS: dict[str, tuple[int, int, int]] = {
    "1080p": (1920, 1080, 6_000_000),
    "720p": (1280, 720, 3_500_000),
    "480p": (854, 480, 1_500_000),
    "360p": (640, 360, 800_000),
    "240p": (426, 240, 400_000),
}

FRAME_RATES: tuple[int | str, ...] = ("auto", 60, 30, 15)

AUTO_START = (1920, 1080, 30)

AUTO_LIMIT = (1920, 1080, 60)

HIGH_FPS_THRESHOLD = 50

MID_FPS_THRESHOLD = 25

HIGH_FPS_BITRATE_FACTOR = 1.6

LOW_FPS_BITRATE_FACTOR = 0.65

GROWN_HIGH_FPS = 60

GROWN_LOW_FPS = 30

FALLBACK_RESOLUTION = "480p"
"""What "auto" sends when the survey found nothing that keeps up."""

FALLBACK_FPS = 30
"""The rate "auto" sends at then."""

RATE_SLACK = 1
"""A source this many fps over the stream's rate is still sent at its own rate."""
