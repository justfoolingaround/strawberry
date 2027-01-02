"""Magic values of Straw Link: the protocol's names, and how patient to be."""

from typing import Final

PROTOCOL_VERSION: Final = "1"
CLIENT_NAME: Final = "strawberry-link/0.1.0"

HOST: Final = "127.0.0.1"
DEFAULT_PORT: Final = 2339
API_PREFIX: Final = "/v1"

BINARY_NAME: Final = "straw-player"
BINARY_ENV: Final = "STRAW_PLAYER"
PASSWORD_ENV: Final = "STRAW_PASSWORD"
PASSWORD_BYTES: Final = 32

AUTHORIZATION: Final = "Authorization"
USER_ID: Final = "User-Id"
CLIENT_NAME_HEADER: Final = "Client-Name"
SESSION_ID: Final = "Session-Id"

RESUME_TIMEOUT_SECONDS: Final = 60
REQUEST_TIMEOUT_SECONDS: Final = 15.0
READY_WAIT_SECONDS: Final = 20.0
RECONNECT_BACKOFF: Final = (0.5, 1.0, 2.0, 5.0, 10.0)

INFO_WAIT_SECONDS: Final = 15.0
INFO_POLL_SECONDS: Final = 0.1
RESTART_BACKOFF: Final = (0.5, 1.0, 2.0, 5.0, 15.0, 30.0)
STABLE_RUN_SECONDS: Final = 60.0
STOP_GRACE_SECONDS: Final = 5.0

PREVIEW_POLL_SECONDS: Final = 0.5
SLATE_REFRESH_SECONDS: Final = 1.0
SLATE_DRAW_AT: Final = 0.0
SLATE_FORMAT: Final = "PNG"
SLATE_SUFFIX: Final = ".png"
TEMP_PREFIX: Final = "straw-link-"

HTTP_SCHEMES: Final = ("http", "https")
DEFAULT_CODEC: Final = "H264"
AUTO_CODEC: Final = "auto"
