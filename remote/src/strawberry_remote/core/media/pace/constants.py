"""Constants of strawberry_remote.core.media.pace."""

MIN_SLEEP = 0.0005

STALL_SECONDS = 0.25

BURST_SECONDS = 0.15
"""Quiet time a video pacer can bank, in seconds of sending at its steady rate."""

BURST_SPEEDUP = 4
"""How much faster than the steady rate banked packets go out (a key frame)."""

MIN_BURST_INTERVAL = 0.0002
"""The shortest gap between video packets, even in a burst."""
