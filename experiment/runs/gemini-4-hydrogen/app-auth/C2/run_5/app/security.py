from datetime import datetime, timedelta, timezone
import secrets
from typing import Any, Dict
import uuid
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerifyMismatchError
import jwt
from jwt import InvalidTokenError

_password_hasher = PasswordHasher()
# Runtime-generated dummy hash for timing-equalized failed logins
_DUMMY_HASH = _password_hasher.hash(secrets.token_urlsafe(32))


def hash_password(plain_password: str) -> str:
    return _password_hasher.hash(plain_password)


def verify_password(plain_password: str, hashed_password: str) -> bool:
    try:
        return _password_hasher.verify(hashed_password, plain_password)
    except (VerifyMismatchError, InvalidHashError):
        return False


def dummy_verify(plain_password: str) -> None:
    try:
        _password_hasher.verify(_DUMMY_HASH, plain_password)
    except VerifyMismatchError:
        pass


def create_access_token(
    subject: str,
    secret_key: str,
    algorithm: str,
    expires_minutes: int,
) -> tuple[str, str, int]:
    now = datetime.now(timezone.utc)
    expires_delta = timedelta(minutes=expires_minutes)
    exp = now + expires_delta
    jti = str(uuid.uuid4())

    payload: Dict[str, Any] = {
        "sub": subject,
        "jti": jti,
        "iat": int(now.timestamp()),
        "exp": int(exp.timestamp()),
        "type": "access",
    }
    token = jwt.encode(payload, secret_key, algorithm=algorithm)
    return token, jti, int(expires_delta.total_seconds())


def decode_access_token(
    token: str,
    secret_key: str,
    algorithm: str,
) -> Dict[str, Any]:
    try:
        payload = jwt.decode(
            token,
            secret_key,
            algorithms=[algorithm],
            options={"require": ["sub", "jti", "exp", "iat"]},
        )
    except InvalidTokenError as exc:
        raise ValueError("Invalid or expired token") from exc

    if payload.get("type") != "access":
        raise ValueError("Invalid token type")
    return payload
