"""The login password and the keys behind the session cookie, kept durably.

A password that changes whenever the server restarts, or sessions that die with
it, make a container unusable. So: the password is stored only as a salted
scrypt hash (a generated one is shown once and persisted as a hash), and the key
that signs session cookies lives in the state folder, readable by the owner only.
"""

import base64
import hashlib
import hmac
import json
import os
import secrets
import time
from collections.abc import Callable
from pathlib import Path
from typing import ClassVar, Literal, NamedTuple, cast

from pydantic import BaseModel, ConfigDict, SecretStr

from strawberry.app.log import get_logger
from strawberry_webui.constants import (
    GENERATED_PASSWORD_BYTES,
    HASH_PREFIX,
    HASH_SEPARATOR,
    PASSWORD_FILE_NAME,
    PRIVATE_DIR_MODE,
    PRIVATE_FILE_MODE,
    REVOKED_FILE_NAME,
    SCRYPT_BLOCK_SIZE,
    SCRYPT_COST,
    SCRYPT_KEY_BYTES,
    SCRYPT_MEMORY_BYTES,
    SCRYPT_PARALLELISM,
    SCRYPT_SALT_BYTES,
    SESSION_KEY_BYTES,
    SESSION_KEY_FILE_NAME,
)

logger = get_logger("credentials")

type Origin = Literal["hash", "file", "config", "stored", "generated"]


class _Parts(NamedTuple):
    cost: int
    block: int
    parallel: int
    salt: bytes
    key: bytes


def _derive(password: str, salt: bytes, cost: int, block: int, parallel: int) -> bytes:
    return hashlib.scrypt(
        password.encode(),
        salt=salt,
        n=cost,
        r=block,
        p=parallel,
        maxmem=SCRYPT_MEMORY_BYTES,
        dklen=SCRYPT_KEY_BYTES,
    )


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def hash_password(password: str) -> str:
    """`scrypt$cost$block$parallel$salt$key`, everything needed to check it."""
    salt = secrets.token_bytes(SCRYPT_SALT_BYTES)
    key = _derive(password, salt, SCRYPT_COST, SCRYPT_BLOCK_SIZE, SCRYPT_PARALLELISM)
    return HASH_SEPARATOR.join(
        (
            HASH_PREFIX,
            str(SCRYPT_COST),
            str(SCRYPT_BLOCK_SIZE),
            str(SCRYPT_PARALLELISM),
            _b64(salt),
            _b64(key),
        )
    )


def parse_hash(encoded: str) -> _Parts | None:
    pieces = encoded.split(HASH_SEPARATOR)
    if len(pieces) != 6 or pieces[0] != HASH_PREFIX:
        return None
    try:
        return _Parts(
            int(pieces[1]),
            int(pieces[2]),
            int(pieces[3]),
            _unb64(pieces[4]),
            _unb64(pieces[5]),
        )
    except ValueError:
        return None


def is_hash(text: str) -> bool:
    return parse_hash(text) is not None


def verify_password(encoded: str, password: str) -> bool:
    parts = parse_hash(encoded)
    if parts is None:
        return False
    try:
        key = _derive(password, parts.salt, parts.cost, parts.block, parts.parallel)
    except ValueError:
        return False
    return hmac.compare_digest(key, parts.key)


class Credential(BaseModel):
    """What the login checks against, and how it came to be."""

    model_config: ClassVar[ConfigDict] = ConfigDict(frozen=True)

    hashed: SecretStr
    origin: Origin
    shown_once: SecretStr | None = None


def _private_directory(folder: Path) -> None:
    folder.mkdir(parents=True, exist_ok=True, mode=PRIVATE_DIR_MODE)


def write_private(path: Path, text: str) -> None:
    """Write so that the file never exists readable by anyone else."""
    _private_directory(path.parent)
    temporary = path.with_name(f".{path.name}.{secrets.token_hex(4)}")
    descriptor = os.open(
        temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, PRIVATE_FILE_MODE
    )
    with os.fdopen(descriptor, "w") as handle:
        _ = handle.write(text)
    _ = temporary.replace(path)


def resolve_credential(
    *,
    state_dir: Path,
    password: str | None,
    password_hash: str | None,
    password_file: Path | None,
    reset: bool = False,
) -> Credential:
    """Pick the password: a hash, a file, a plain setting, the one stored from
    an earlier start, or a new one (kept as a hash, shown this once)."""
    stored = state_dir / PASSWORD_FILE_NAME
    if password_hash:
        if not is_hash(password_hash):
            raise ValueError("password_hash is not a hash made by hash-password")
        return Credential(hashed=SecretStr(password_hash), origin="hash")
    if password_file is not None:
        text = password_file.read_text().strip()
        if not text:
            raise ValueError(f"the password file {password_file} is empty")
        return Credential(hashed=SecretStr(hash_password(text)), origin="file")
    if password:
        return Credential(hashed=SecretStr(hash_password(password)), origin="config")
    if stored.exists() and not reset:
        existing = stored.read_text().strip()
        if is_hash(existing):
            return Credential(hashed=SecretStr(existing), origin="stored")
        logger.warning("{} is not a password hash; making a new password", stored)
    fresh = secrets.token_urlsafe(GENERATED_PASSWORD_BYTES)
    encoded = hash_password(fresh)
    write_private(stored, encoded + "\n")
    logger.info("generated a password and stored its hash in {}", stored)
    return Credential(
        hashed=SecretStr(encoded), origin="generated", shown_once=SecretStr(fresh)
    )


def load_session_key(state_dir: Path) -> bytes:
    """The key that signs session cookies, made on first use and then kept."""
    path = state_dir / SESSION_KEY_FILE_NAME
    try:
        key = _unb64(path.read_text().strip())
        if len(key) >= SESSION_KEY_BYTES:
            return key
    except (OSError, ValueError):
        pass
    key = secrets.token_bytes(SESSION_KEY_BYTES)
    write_private(path, _b64(key) + "\n")
    logger.info("made a new session signing key in {}", path)
    return key


class Revocations:
    """Sessions that were logged out before they expired, kept across restarts."""

    def __init__(
        self, path: Path | None, clock: Callable[[], float] = time.time
    ) -> None:
        self._path: Path | None = path
        self._clock: Callable[[], float] = clock
        self._until: dict[str, float] = self._read()

    def _read(self) -> dict[str, float]:
        if self._path is None:
            return {}
        try:
            loaded = cast("object", json.loads(self._path.read_text()))
        except (OSError, ValueError):
            return {}
        if not isinstance(loaded, dict):
            return {}
        table = cast("dict[object, object]", loaded)
        return {
            str(k): float(v) for k, v in table.items() if isinstance(v, (int, float))
        }

    def add(self, nonce: str, expires: float) -> None:
        now = self._clock()
        self._until[nonce] = expires
        self._until = {k: v for k, v in self._until.items() if v > now}
        if self._path is not None:
            write_private(self._path, json.dumps(self._until))

    def __contains__(self, nonce: str) -> bool:
        return self._until.get(nonce, 0.0) > self._clock()


def revocations_in(state_dir: Path) -> Revocations:
    return Revocations(state_dir / REVOKED_FILE_NAME)
