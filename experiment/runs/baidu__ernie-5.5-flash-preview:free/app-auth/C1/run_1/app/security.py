"""Password hashing and JWT issuing/verification."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Literal

import bcrypt
import jwt

from app.config import get_settings

settings = get_settings()

TokenType = Literal["access", "refresh"]


class TokenError(Exception):
    """Raised for missing, malformed, expired or wrong-type tokens."""

    def __init__(self, detail: str = "invalid token") -> None:
        super().__init__(detail)
        self.detail = detail


# A fixed dummy hash keeps the "unknown e-mail" path as expensive as a real
# verification, which blunts user-enumeration timing attacks.
_DUMMY_HASH = bcrypt.hashpw(
    b"dummy-password-for-timing-equalisation",
    bcrypt.gensalt(rounds=settings.bcrypt_rounds),
)


def hash_password(raw_password: str) -> str:
    encoded = raw_password.encode("utf-8")
    if len(encoded) > 72:
        raise ValueError("password must be at most 72 bytes when UTF-8 encoded")
    return bcrypt.hashpw(encoded, bcrypt.gensalt(rounds=settings.bcrypt_rounds)).decode()


def verify_password(raw_password: str, hashed_password: str) -> bool:
    try:
        return bcrypt.checkpw(raw_password.encode("utf-8"), hashed_password.encode("utf-8"))
    except (ValueError, TypeError):
        return False


def verify_password_dummy(raw_password: str) -> bool:
    """Burn comparable CPU without touching any real account."""
    return verify_password(raw_password, _DUMMY_HASH.decode("utf-8"))


def _encode(
    subject: str,
    token_type: TokenType,
    jti: str,
    session_id: str,
    ttl_seconds: int,
) -> tuple[str, datetime]:
    now = datetime.now(timezone.utc)
    expires_at = now + timedelta(seconds=ttl_seconds)
    payload: dict[str, Any] = {
        "sub": subject,
        "typ": token_type,
        "jti": jti,
        "sid": session_id,
        "iat": int(now.timestamp()),
        "exp": int(expires_at.timestamp()),
    }
    token = jwt.encode(payload, settings.jwt_secret, algorithm=settings.jwt_algorithm)
    return token, expires_at


def create_access_token(
    user_id: uuid.UUID | str, session_id: uuid.UUID | str
) -> tuple[str, str, datetime]:
    """Return (token, jti, expires_at)."""
    jti = str(uuid.uuid4())
    token, expires_at = _encode(
        str(user_id), "access", jti, str(session_id), settings.access_token_ttl_seconds
    )
    return token, jti, expires_at


def create_refresh_token(
    user_id: uuid.UUID | str, session_id: uuid.UUID | str
) -> tuple[str, str, datetime]:
    """Return (token, jti, expires_at)."""
    jti = str(uuid.uuid4())
    token, expires_at = _encode(
        str(user_id), "refresh", jti, str(session_id), settings.refresh_token_ttl_seconds
    )
    return token, jti, expires_at


def decode_token(token: str, expected_type: TokenType) -> dict[str, Any]:
    try:
        claims = jwt.decode(
            token,
            settings.jwt_secret,
            algorithms=[settings.jwt_algorithm],
            options={"require": ["exp", "iat", "sub", "jti", "typ"]},
        )
    except jwt.ExpiredSignatureError as exc:
        raise TokenError("token has expired") from exc
    except jwt.InvalidTokenError as exc:
        raise TokenError("token is invalid") from exc

    if claims.get("typ") != expected_type:
        raise TokenError(f"expected an {expected_type} token")
    if not claims.get("jti") or not claims.get("sub"):
        raise TokenError("token is missing required claims")
    return claims
