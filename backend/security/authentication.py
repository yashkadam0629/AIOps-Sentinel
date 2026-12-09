"""Password hashing and JWT tokens.

bcrypt is used directly (passlib is unmaintained and breaks with bcrypt>=4.1).
The login endpoint and role-checking dependencies build on these in Phase 7.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import bcrypt
from jose import JWTError, jwt

from backend.config import get_settings
from backend.utils.exceptions import AuthenticationError
from backend.utils.helpers import utcnow

_BCRYPT_MAX_BYTES = 72  # bcrypt ignores anything longer; reject instead of silently truncating


def hash_password(password: str) -> str:
    raw = password.encode("utf-8")
    if len(raw) > _BCRYPT_MAX_BYTES:
        raise ValueError("password must be at most 72 bytes")
    if len(password) < 8:
        raise ValueError("password must be at least 8 characters")
    return bcrypt.hashpw(raw, bcrypt.gensalt(rounds=12)).decode("ascii")


def verify_password(password: str, password_hash: str) -> bool:
    try:
        return bcrypt.checkpw(password.encode("utf-8"), password_hash.encode("ascii"))
    except ValueError:
        return False


def create_access_token(subject: str, role: str, *, expires_minutes: int | None = None) -> str:
    settings = get_settings()
    now = utcnow()
    expire = now + timedelta(minutes=expires_minutes or settings.access_token_expire_minutes)
    claims: dict[str, Any] = {"sub": subject, "role": role, "iat": int(now.timestamp()), "exp": int(expire.timestamp())}
    return jwt.encode(claims, settings.secret_key.get_secret_value(), algorithm=settings.jwt_algorithm)


def decode_access_token(token: str) -> dict[str, Any]:
    settings = get_settings()
    try:
        claims: dict[str, Any] = jwt.decode(
            token, settings.secret_key.get_secret_value(), algorithms=[settings.jwt_algorithm]
        )
    except JWTError as exc:
        raise AuthenticationError("Invalid or expired token") from exc
    if "sub" not in claims or "role" not in claims:
        raise AuthenticationError("Malformed token")
    return claims
