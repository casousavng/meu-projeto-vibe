import secrets
from datetime import datetime, timedelta, timezone

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError

from .config import Settings

_ph = PasswordHasher()  # Argon2id with library defaults
# Used to equalize timing when the email does not exist (prevents user enumeration by timing).
_DUMMY_HASH = _ph.hash(secrets.token_urlsafe(32))


def hash_password(password: str) -> str:
    return _ph.hash(password)


def verify_password(stored_hash: str, password: str) -> bool:
    try:
        return _ph.verify(stored_hash, password)
    except (VerificationError, InvalidHashError):
        return False


def verify_dummy(password: str) -> None:
    try:
        _ph.verify(_DUMMY_HASH, password)
    except (VerificationError, InvalidHashError):
        pass


def create_access_token(user_id: int, jti: str, s: Settings) -> str:
    now = datetime.now(timezone.utc)
    payload = {
        "sub": str(user_id),
        "jti": jti,
        "iss": s.jwt_issuer,
        "aud": s.jwt_audience,
        "iat": now,
        "nbf": now,
        "exp": now + timedelta(seconds=s.jwt_ttl_seconds),
    }
    return jwt.encode(payload, s.jwt_secret, algorithm="HS256")


def decode_access_token(token: str, s: Settings) -> dict:
    return jwt.decode(
        token,
        s.jwt_secret,
        algorithms=["HS256"],  # explicit allow-list prevents algorithm confusion
        audience=s.jwt_audience,
        issuer=s.jwt_issuer,
        options={"require": ["exp", "iat", "nbf", "sub", "jti", "iss", "aud"]},
    )
