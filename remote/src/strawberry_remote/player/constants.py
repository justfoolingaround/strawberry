"""Constants of strawberry_remote.player."""

TICK_SECONDS = 1.0

CANCEL_SECONDS = 8.0

BUFFERING_REFRESH = 0.5

REASONS = {
    "finished": "finished",
    "skip": "skipped",
    "restage": "reopened",
    "live_edge": "rejoined live",
    "failed": "failed",
    "gave_up": "stopped: the stream kept dropping",
}

GAVE_UP = "gave_up"
"""Why an item ended when its stream kept dropping and playback stopped."""

DROPS_ALLOWED = 3
"""Stream drops within DROPS_WINDOW_SECONDS after which playback stops."""

DROPS_WINDOW_SECONDS = 180.0
"""How long a stream drop counts against reopening the stream again."""

REOPEN_BACKOFF_SECONDS = 2.0
"""Wait before reopening a dropped stream, doubled for each recent drop."""

RESUME_REWIND_SECONDS = 2.0

RECONNECT_BACKOFF = (2.0, 5.0, 15.0, 30.0)

STABLE_SESSION_SECONDS = 120.0
"""A Discord session up this long resets the reconnect backoff."""

FATAL_CLOSES_ALLOWED = 3
"""Sessions in a row Discord ends as refused (bad token) before no more are opened."""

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
