"""Constants of strawberry.app.player."""

TICK_SECONDS = 1.0

CANCEL_SECONDS = 8.0

BUFFERING_REFRESH = 0.5

REASONS = {
    "finished": "finished",
    "skip": "skipped",
    "restage": "reopened",
    "live_edge": "rejoined live",
}

RESUME_REWIND_SECONDS = 2.0

RECONNECT_BACKOFF = (2.0, 5.0, 15.0, 30.0)

CLOSE_SECONDS = 8.0

MIN_REVIEW_SECONDS = 0.05

REVIEW_WATCHDOG_SECONDS = 2.0
