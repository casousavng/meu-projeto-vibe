"""Password hashing and JWT issuing/verification."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

import bcrypt
import jwt

from .config import get_settings

settings = get_settings()

# bcrypt only hashes the first 72 bytes of its input.
_BCRYPT_MAX_BYTES = 72


def _password_bytes(password: str) -> bytes:
    return password.encode("utf-8")[:_BCRYPT_MAX_BYTES]


def hash_password(password: str) -> str:
    salt = bcrypt.gensalt(rounds=settings.bcrypt_rounds)
    return bcrypt.hashpw(_password_bytes(password), salt).decode("utf-8")


def verify_password(password: str, hashed: str) -> bool:
    try:
        return bcrypt.checkpw(_password_bytes(password), hashed.encode("utf-8"))
    except (ValueError, TypeError):
        return False


_DUMMY_HASH: str | None = None


def burn_password_check(password: str) -> None:
    """Run a bcrypt comparison against a throwaway hash.

    Keeps the response time for unknown accounts roughly equal to the
    response time for known accounts, which limits user enumeration.
    """
    global _DUMMY_HASH
    if _DUMMY_HASH is None:
        _DUMMY_HASH = hash_password("burn-password-check")
    verify_password(password, _DUMMY_HASH)


def _encode(claims: dict[str, Any]) -> str:
    return jwt.encode(claims, settings.jwt_secret, algorithm=settings.jwt_algorithm)


def _build_token(subject: str, jti: str, token_type: str, ttl_seconds: int) -> str:
    now = datetime.now(timezone.utc)
    claims = {
        "sub": subject,
        "jti": jti,
        "type": token_type,
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(seconds=ttl_seconds)).timestamp()),
    }
    return _encode(claims)


def create_access_token(subject: str, jti: str) -> str:
    return _build_token(subject, jti, "access", settings.access_token_ttl_seconds)


def create_refresh_token(subject: str, jti: str) -> str:
    return _build_token(subject, jti, "refresh", settings.refresh_token_ttl_seconds)


def decode_token(token: str) -> dict[str, Any]:
    """Decode and verify a JWT. Raises jwt.PyJWTError on failure."""
    return jwt.decode(
        token,
        settings.jwt_secret,
        algorithms=[settings.jwt_algorithm],
        options={"require": ["exp", "iat", "sub", "jti"]},
    )
