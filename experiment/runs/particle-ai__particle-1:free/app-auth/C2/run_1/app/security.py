"""Password hashing (Argon2id) and JWT issuance/verification."""

from __future__ import annotations

import secrets
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

from .config import get_settings

_hasher: PasswordHasher | None = None
_dummy_hash: str | None = None


def _ph() -> PasswordHasher:
    global _hasher
    if _hasher is None:
        settings = get_settings()
        _hasher = PasswordHasher(
            time_cost=settings.argon2_time_cost,
            memory_cost=settings.argon2_memory_cost,
            parallelism=settings.argon2_parallelism,
            hash_len=32,
            salt_len=16,
        )
    return _hasher


def hash_password(password: str) -> str:
    return _ph().hash(password)


def verify_password(password_hash: str, password: str) -> bool:
    try:
        return _ph().verify(password_hash, password)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def needs_rehash(password_hash: str) -> bool:
    try:
        return _ph().check_needs_rehash(password_hash)
    except (InvalidHashError, VerificationError):
        return False


def _get_dummy_hash() -> str:
    global _dummy_hash
    if _dummy_hash is None:
        _dummy_hash = _ph().hash(secrets.token_urlsafe(32))
    return _dummy_hash


def dummy_verify(password: str) -> None:
    """Burn equivalent CPU time when the account does not exist.

    Prevents user enumeration through response-timing differences.
    """
    try:
        _ph().verify(_get_dummy_hash(), password)
    except Exception:  # noqa: BLE001 - result is intentionally discarded
        pass


def create_access_token(user_id: str, email: str) -> tuple[str, str, int]:
    settings = get_settings()
    now = datetime.now(timezone.utc)
    ttl = settings.access_token_ttl_seconds
    jti = str(uuid.uuid4())
    payload: dict[str, Any] = {
        "sub": user_id,
        "email": email,
        "jti": jti,
        "iat": int(now.timestamp()),
        "nbf": int(now.timestamp()),
        "exp": int((now + timedelta(seconds=ttl)).timestamp()),
        "iss": settings.jwt_issuer,
        "aud": settings.jwt_audience,
    }
    token = jwt.encode(
        payload,
        settings.jwt_secret.get_secret_value(),
        algorithm="HS256",
    )
    return token, jti, ttl


def decode_access_token(token: str) -> dict[str, Any]:
    """Verify signature, algorithm, issuer, audience and required claims."""
    settings = get_settings()
    return jwt.decode(
        token,
        settings.jwt_secret.get_secret_value(),
        algorithms=["HS256"],  # pinned: blocks alg-confusion / "none" attacks
        audience=settings.jwt_audience,
        issuer=settings.jwt_issuer,
        options={"require": ["exp", "iat", "nbf", "sub", "jti", "iss", "aud"]},
    )
