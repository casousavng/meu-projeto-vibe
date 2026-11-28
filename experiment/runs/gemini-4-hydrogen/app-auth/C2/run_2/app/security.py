import os
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import UUID, uuid4

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerifyMismatchError

from app.config import Settings

_password_hasher = PasswordHasher(
    time_cost=3,
    memory_cost=65536,
    parallelism=4,
    hash_len=32,
    salt_len=16,
)

# Runtime-generated dummy hash prevents user enumeration via timing without hardcoded secrets.
_DUMMY_HASH: str = _password_hasher.hash(os.urandom(32).hex())


def hash_password(plain_password: str) -> str:
    return _password_hasher.hash(plain_password)


def verify_password(plain_password: str, password_hash: str) -> bool:
    try:
        return _password_hasher.verify(password_hash, plain_password)
    except (VerifyMismatchError, InvalidHashError):
        return False


def verify_dummy_password(plain_password: str) -> None:
    try:
        _password_hasher.verify(_DUMMY_HASH, plain_password)
    except (VerifyMismatchError, InvalidHashError):
        pass


def create_access_token(user_id: UUID, settings: Settings) -> tuple[str, str, int]:
    now = datetime.now(timezone.utc)
    ttl_seconds = settings.access_token_expire_minutes * 60
    expires_at = now + timedelta(seconds=ttl_seconds)
    jti = str(uuid4())

    payload: dict[str, Any] = {
        "sub": str(user_id),
        "jti": jti,
        "iat": int(now.timestamp()),
        "exp": int(expires_at.timestamp()),
    }

    token = jwt.encode(
        payload,
        settings.jwt_secret_key.get_secret_value(),
        algorithm=settings.jwt_algorithm,
    )
    return token, jti, ttl_seconds


def decode_access_token(token: str, settings: Settings) -> dict[str, Any]:
    return jwt.decode(
        token,
        settings.jwt_secret_key.get_secret_value(),
        algorithms=[settings.jwt_algorithm],
        options={"require": ["exp", "iat", "sub", "jti"]},
    )
