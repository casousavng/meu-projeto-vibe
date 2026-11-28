"""Password hashing and JWT helpers."""

import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

import bcrypt
import jwt

from .config import get_settings

settings = get_settings()

# Pre-computed hash used to keep login timing roughly constant when the
# supplied email does not exist (mitigates user enumeration via timing).
_DUMMY_HASH = bcrypt.hashpw(b"dummy-password-for-timing", bcrypt.gensalt(rounds=4)).decode()


def hash_password(password: str) -> str:
    return bcrypt.hashpw(
        password.encode("utf-8"), bcrypt.gensalt(rounds=settings.bcrypt_rounds)
    ).decode("utf-8")


def verify_password(password: str, hashed_password: str) -> bool:
    try:
        return bcrypt.checkpw(password.encode("utf-8"), hashed_password.encode("utf-8"))
    except (ValueError, TypeError):
        return False


def verify_dummy_password(password: str) -> None:
    """Burn comparable CPU time when the account does not exist."""
    verify_password(password, _DUMMY_HASH)


def create_access_token(
    subject: str,
    jti: str | None = None,
    ttl_seconds: int | None = None,
) -> tuple[str, str, int]:
    """Return ``(token, jti, ttl_seconds)``."""
    ttl = ttl_seconds if ttl_seconds is not None else settings.access_token_ttl_seconds
    token_id = jti or str(uuid.uuid4())
    now = datetime.now(timezone.utc)

    payload: dict[str, Any] = {
        "sub": subject,
        "jti": token_id,
        "iss": settings.app_name,
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(seconds=ttl)).timestamp()),
    }
    token = jwt.encode(payload, settings.jwt_secret, algorithm=settings.jwt_algorithm)
    return token, token_id, ttl


def decode_token(token: str) -> dict[str, Any]:
    """Decode and validate a JWT. Raises ``jwt.PyJWTError`` on failure."""
    return jwt.decode(
        token,
        settings.jwt_secret,
        algorithms=[settings.jwt_algorithm],
        issuer=settings.app_name,
        options={"require": ["exp", "iat", "sub", "jti"]},
    )
