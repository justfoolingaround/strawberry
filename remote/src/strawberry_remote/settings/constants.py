"""Constants of strawberry_remote.settings."""

import re

CONFIG_ENV = "STRAWBERRY_CONFIG"

ENV_PREFIX = "STRAWBERRY_"

ENV_NESTING = "__"

DEFAULT_CONFIG_FILES = ("strawberry.yaml", "strawberry.yml")

DEFAULT_HOST = "127.0.0.1"

DEFAULT_PORT = 8080

DEFAULT_SESSION_DAYS = 30

DEFAULT_MAX_FAILURES = 5

DEFAULT_LOCKOUT_SECONDS = 60.0

DEFAULT_STALL_AFTER_SECONDS = 1.0

DEFAULT_PREFETCH_SECONDS = 30.0

DEFAULT_UPNEXT_SECONDS = 12.0

MAX_PORT = 65535

MAX_PREFETCH_SECONDS = 600.0

STATE_FOLDER_NAME = "strawberry"

LEDGER_FILE_NAME = "webui.sqlite3"

BASE_PATH_PATTERN = re.compile(r"[A-Za-z0-9._~\-]+(?:/[A-Za-z0-9._~\-]+)*")

OLD_KEYS = frozenset({"voice"})
"""Sections nothing reads any more: accepted, so that older files still load."""

OLD_WIRE_KEYS = frozenset({"engine", "payload_types", "rich_extension"})
"""The same, of `wire`: they were the Python engine's."""
