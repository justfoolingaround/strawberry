"""One shared password, then a signed session cookie.

Deliberately small: the server fronts an account that can speak in Discord, so
the part that matters is that it fails closed (no password configured means it
does not start), that guessing is slow, and that a login survives a restart: the
cookie carries its own expiry and signature (itsdangerous does the signing), the
signing key is kept in the state folder, and a logout is remembered there too.
"""

import hashlib
import hmac
import secrets
import time
from collections import defaultdict
from collections.abc import Callable
from typing import cast, final

from itsdangerous import BadData, URLSafeSerializer

from strawberry_remote.web.constants import (
    LOCKOUT_SECONDS,
    MAX_FAILURES,
    SESSION_KEY_BYTES,
    SESSION_NONCE_BYTES,
    SESSION_SECONDS,
    SESSION_TOKEN_SALT,
)
from strawberry_remote.web.credentials import (
    Revocations,
    hash_password,
    is_hash,
    verify_password,
)


@final
class Authenticator:
    def __init__(
        self,
        password: str,
        *,
        key: bytes | None = None,
        revocations: Revocations | None = None,
        session_seconds: float = SESSION_SECONDS,
        max_failures: int = MAX_FAILURES,
        lockout_seconds: float = LOCKOUT_SECONDS,
        clock: Callable[[], float] = time.time,
    ) -> None:
        """`password` is the password itself, or a hash made by `hash_password`."""
        if not password:
            raise ValueError("a password is required")
        self._hashed: str = password if is_hash(password) else hash_password(password)
        secret = key if key is not None else secrets.token_bytes(SESSION_KEY_BYTES)
        # bound to the password, so changing it ends every login
        self._signer: URLSafeSerializer = URLSafeSerializer(
            hmac.digest(secret, self._hashed.encode(), hashlib.sha256),
            salt=SESSION_TOKEN_SALT,
            signer_kwargs={"digest_method": hashlib.sha256},
        )
        self._revoked: Revocations = (
            revocations if revocations is not None else Revocations(None, clock)
        )
        self.session_seconds: float = session_seconds
        self._max_failures: int = max_failures
        self._lockout_seconds: float = lockout_seconds
        self._clock: Callable[[], float] = clock
        self._failures: dict[str, list[float]] = defaultdict(list)

    def locked_out(self, who: str) -> bool:
        now = self._clock()
        recent = [t for t in self._failures[who] if now - t < self._lockout_seconds]
        self._failures[who] = recent
        return len(recent) >= self._max_failures

    def login(self, who: str, password: str) -> str | None:
        """A new session token, or None for a wrong password."""
        if self.locked_out(who):
            return None
        if not verify_password(self._hashed, password):
            self._failures[who].append(self._clock())
            return None
        _ = self._failures.pop(who, None)
        return self._issue()

    def _issue(self) -> str:
        expires = int(self._clock() + self.session_seconds)
        nonce = secrets.token_hex(SESSION_NONCE_BYTES)
        return self._signer.dumps([expires, nonce])

    def _read(self, token: str) -> tuple[int, str] | None:
        """(expiry, nonce) of a token that was signed by this server."""
        try:
            body = cast("object", self._signer.loads(token))
        except BadData:
            return None
        if self._signer.dumps(body) != token:
            return (
                None  # a spelling that decodes the same is still not the token issued
            )
        if not isinstance(body, list):
            return None
        fields = cast("list[object]", body)
        if len(fields) != 2:
            return None
        expires, nonce = fields
        if isinstance(expires, int) and isinstance(nonce, str):
            return expires, nonce
        return None

    def valid(self, token: str | None) -> bool:
        if not token:
            return False
        read = self._read(token)
        if read is None:
            return False
        expires, nonce = read
        return expires >= self._clock() and nonce not in self._revoked

    def logout(self, token: str | None) -> None:
        read = self._read(token) if token else None
        if read is not None:
            self._revoked.add(read[1], read[0])
