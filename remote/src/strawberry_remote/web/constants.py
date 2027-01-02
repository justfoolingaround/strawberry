"""Constants of strawberry_remote.web."""

COOKIE_NAME = "sb_session"

SESSION_SECONDS = 30 * 24 * 3600

MAX_FAILURES = 5

LOCKOUT_SECONDS = 60.0

DEFAULT_HOST = "127.0.0.1"

DEFAULT_PORT = 8080

GENERATED_PASSWORD_BYTES = 9

SESSION_TOKEN_BYTES = 32

HASH_PREFIX = "$argon2"

PASSWORD_FILE_NAME = "password.hash"

NEW_PASSWORD_FILE_NAME = "login-password.txt"
"""Where a new password is left when the output is not a terminal (it is kept)."""

SESSION_KEY_FILE_NAME = "session.key"

REVOKED_FILE_NAME = "revoked.json"

SESSION_KEY_BYTES = 32

SESSION_NONCE_BYTES = 12

PRIVATE_FILE_MODE = 0o600

PRIVATE_DIR_MODE = 0o700

REDIRECT_PERMANENT = 308

SESSION_TOKEN_SALT = "strawberry-session"
