"""Constants of strawberry.app.player."""

TICK_SECONDS = 1.0

CANCEL_SECONDS = 8.0

BUFFERING_REFRESH = 0.5

REASONS = {
    "finished": "finished",
    "skip": "skipped",
    "restage": "reopened",
    "live_edge": "rejoined live",
    "failed": "failed",
}

RESUME_REWIND_SECONDS = 2.0

RECONNECT_BACKOFF = (2.0, 5.0, 15.0, 30.0)

CLOSE_SECONDS = 8.0

MIN_REVIEW_SECONDS = 0.05

REVIEW_WATCHDOG_SECONDS = 2.0

BRIEF_ITEMS = 3
"""Items of a list a command's log line shows before saying how many more."""

BRIEF_TEXT = 120
"""Characters of a text a command's log line shows."""

PLAYING = "stop playback first: the survey needs the machine to itself"
"""Why a device survey cannot start while something plays."""

MEDIA_LOST = "media_lost"
"""Why an item stopped when its Go Live connection died and could not resume."""

FAILED = "failed"
"""Why an item stopped when its source kept failing and playback gave up on it."""
