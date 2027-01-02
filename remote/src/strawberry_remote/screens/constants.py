"""Constants of strawberry_remote.screens."""

KEEP_DECODING_SECONDS = 15.0

PICTURE_REUSE_SECONDS = 10

RELEASE_GRACE_SECONDS = 0.5

IDLE_CHECK_SECONDS = 3.0

FADE_SECONDS = 0.45

SPIN_SECONDS = 1.2

SPIN_ARC_DEGREES = 100

TITLES_LISTED = 3

IDLE_HINT = "Add something from the remote to start"

type Colour = tuple[int, int, int]

BACKGROUND: Colour = (16, 14, 22)
PANEL: Colour = (28, 25, 38)
ACCENT: Colour = (240, 84, 109)
TEXT: Colour = (238, 234, 244)
MUTED: Colour = (150, 143, 165)
DANGER: Colour = (255, 120, 120)

SPINNING = frozenset({"loading", "buffering"})

SECONDS_PER_MINUTE = 60

SECONDS_PER_HOUR = 3600
