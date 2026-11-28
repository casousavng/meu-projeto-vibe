"""Password hashing (Argon2id) and JWT issuing / verification."""

from __future__ import annotations

import hashlib
import secrets
import uuid
from datetime import datetime, timedelta, timezone
from typing import Final

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

from .config import Settings

MIN_PASSWORD_LENGTH: Final[int] = 12
MAX_PASSWORD_LENGTH: Final[int] = 128

# Argon2id: OWASP-aligned cost (m=64 MiB, t=3, p=4).
_ARGON2 = PasswordHasher(
    time_cost=3,
    memory_cost=65_536,
    parallelism=4,
    hash_len=32,
    salt_len=16,
)

_DUMMY_HASH: str | None = None


class WeakPasswordError(ValueError):
    """Raised when a candidate password violates the password policy."""


# ------------------------------------------------------------------- passwords
def hash_password(password: str) -> str:
    return _ARGON2.hash(password)


def _dummy_hash() -> str:
    """A throw-away hash used to equalise timing for unknown accounts."""
    global _DUMMY_HASH
    if _DUMMY_HASH is None:
        _DUMMY_HASH = _ARGON2.hash(secrets.token_urlsafe(32))
    return _DUMMY_HASH


def verify_password(password: str, password_hash: str) -> bool:
    try:
        return _ARGON2.verify(password_hash, password)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def verify_password_dummy(password: str) -> None:
    """Burn the same CPU as a real verification (anti-enumeration)."""
    verify_password(password, _dummy_hash())


def needs_rehash(password_hash: str) -> bool:
    return _ARGON2.check_needs_rehash(password_hash)


def validate_password_strength(password: str, email: str) -> None:
    if len(password) < MIN_PASSWORD_LENGTH:
        raise WeakPasswordError(
            f"password must be at least {MIN_PASSWORD_LENGTH} characters long"
        )
    if len(password) > MAX_PASSWORD_LENGTH:
        raise WeakPasswordError(
            f"password must be at most {MAX_PASSWORD_LENGTH} characters long"
        )

    classes = sum(
        (
            any(ch.islower() for ch in password),
            any(ch.isupper() for ch in password),
            any(ch.isdigit() for ch in password),
            any(not ch.isalnum() for ch in password),
        )
    )
    if classes < 3:
        raise WeakPasswordError(
            "password must combine at least three of: lowercase, uppercase, digit, symbol"
        )

    local_part = email.split("@", 1)[0].lower()
    if len(local_part) >= 4 and local_part in password.lower():
        raise WeakPasswordError("password must not contain the e-mail local part")


# ----------------------------------------------------------------------- tokens
def create_access_token(
    settings: Settings, *, user_id: uuid.UUID, session_id: str, jti: str
) -> tuple[str, int]:
    now = datetime.now(timezone.utc)
    expires_at = now + timedelta(seconds=settings.access_token_ttl_seconds)
    payload = {
        "sub": str(user_id),
        "sid": session_id,
        "jti": jti,
        "typ": "access",
        "iss": settings.jwt_issuer,
        "aud": settings.jwt_audience,
        "iat": int(now.timestamp()),
        "exp": int(expires_at.timestamp()),
    }
    token = jwt.encode(
        payload, settings.jwt_private_key_pem, algorithm=settings.jwt_algorithm
    )
    return token, settings.access_token_ttl_seconds


def decode_access_token(settings: Settings, token: str) -> dict[str, str]:
    claims = jwt.decode(
        token,
        settings.jwt_public_key_pem,
        algorithms=[settings.jwt_algorithm],
        audience=settings.jwt_audience,
        issuer=settings.jwt_issuer,
        options={
            "require": ["exp", "iat", "sub", "sid", "jti", "typ"],
            "verify_aud": True,
        },
    )
    if claims.get("typ") != "access":
        raise jwt.InvalidTokenError("unexpected token type")
    return claims


def generate_refresh_token() -> str:
    """Opaque, high-entropy, single-use refresh token."""
    return secrets.token_urlsafe(48)


def digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()
