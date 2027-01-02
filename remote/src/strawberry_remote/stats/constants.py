"""Constants of strawberry_remote.stats."""

MIN_SAMPLE_SECONDS = 0.9

LAG_INTERVAL_SECONDS = 0.25

BYTES_PER_MEGABYTE = 1024 * 1024

BITS_PER_BYTE = 8

KILOBIT = 1000.0

MILLISECONDS = 1000.0

PERCENT = 100.0

BUSIEST_THREADS = 5
"""How many threads the CPU breakdown lists."""

MIN_THREAD_PERCENT = 0.5
"""Threads using less than this share of one core are left out of the list."""

THREAD_NAME_FILE = "/proc/self/task/{tid}/comm"
"""Where Linux keeps a thread's name."""

HEALTH_WINDOW_SECONDS = 20.0

HEALTH_SAMPLE_SECONDS = 1.0

SLOW_HEARTBEAT_MS = 500.0

MISSED_HEARTBEATS = 1

DROPS_BEFORE_CATCHING_UP = 5
