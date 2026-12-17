"""Staff sign-in: password hashing, signed session cookies and CSRF tokens.

There is no default password. The staff password hash comes from the environment
variable PERPUSTAKAAN_STAFF_PASSWORD_HASH (made with `python -m perpustakaan hash-password`).
For local demos only, `--dev-staff` creates a random password for that run and prints it.
Without either, staff pages stay locked.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
from dataclasses import dataclass

HASH_PREFIX = "scrypt"
SEP = "$"
SCRYPT_N, SCRYPT_R, SCRYPT_P = 2**14, 8, 1
SESSION_COOKIE = "perpustakaan_staff"
LOGIN_CSRF_COOKIE = "perpustakaan_login_csrf"
SESSION_SECONDS = 8 * 60 * 60
MIN_PASSWORD_LENGTH = 8


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def _unb64(data: str) -> bytes:
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))


def hash_password(password: str) -> str:
    """scrypt hash: 'scrypt', n, r, p, salt and hash joined by dollar signs."""
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(
        password.encode(), salt=salt, n=SCRYPT_N, r=SCRYPT_R, p=SCRYPT_P, dklen=32
    )
    parts = [
        HASH_PREFIX,
        str(SCRYPT_N),
        str(SCRYPT_R),
        str(SCRYPT_P),
        _b64(salt),
        _b64(digest),
    ]
    return "$".join(parts)


def verify_password(password: str, stored: str) -> bool:
    try:
        prefix, n, r, p, salt, digest = stored.split("$")
        if prefix != HASH_PREFIX:
            return False
        n, r, p = int(n), int(r), int(p)
        # Refuse absurd parameters from a malformed or hostile config value.
        if not (2**10 <= n <= 2**17 and 1 <= r <= 32 and 1 <= p <= 16):
            return False
        expected = _unb64(digest)
        actual = hashlib.scrypt(
            password.encode(), salt=_unb64(salt), n=n, r=r, p=p, dklen=len(expected)
        )
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(actual, expected)


def valid_hash_format(stored: str) -> bool:
    parts = stored.split("$")
    if len(parts) != 6 or parts[0] != HASH_PREFIX:
        return False
    try:
        int(parts[1]), int(parts[2]), int(parts[3])
        return len(_unb64(parts[4])) >= 8 and len(_unb64(parts[5])) >= 16
    except ValueError:
        return False


@dataclass(frozen=True)
class StaffSession:
    csrf: str
    expires: int


class Sessions:
    """Signed (not encrypted) staff session cookies: payload.signature, HMAC-SHA256."""

    def __init__(self, secret: bytes | None = None) -> None:
        # Random per process unless configured: restarting signs everyone out.
        self._secret = secret or secrets.token_bytes(32)

    def _sign(self, payload: str) -> str:
        return _b64(hmac.new(self._secret, payload.encode(), hashlib.sha256).digest())

    def issue(self, now: float | None = None) -> tuple[str, StaffSession]:
        session = StaffSession(
            csrf=secrets.token_urlsafe(24),
            expires=int(now if now is not None else time.time()) + SESSION_SECONDS,
        )
        payload = _b64(
            json.dumps(
                {"csrf": session.csrf, "exp": session.expires}, separators=(",", ":")
            ).encode()
        )
        return f"{payload}.{self._sign(payload)}", session

    def read(self, cookie: str | None, now: float | None = None) -> StaffSession | None:
        if not cookie or cookie.count(".") != 1:
            return None
        payload, signature = cookie.split(".")
        if not hmac.compare_digest(signature, self._sign(payload)):
            return None
        try:
            data = json.loads(_unb64(payload))
            session = StaffSession(csrf=str(data["csrf"]), expires=int(data["exp"]))
        except (ValueError, KeyError, TypeError):
            return None
        if session.expires <= (now if now is not None else time.time()):
            return None
        return session


def new_token() -> str:
    return secrets.token_urlsafe(24)


def tokens_match(a: str | None, b: str | None) -> bool:
    return bool(a) and bool(b) and hmac.compare_digest(a.encode(), b.encode())
