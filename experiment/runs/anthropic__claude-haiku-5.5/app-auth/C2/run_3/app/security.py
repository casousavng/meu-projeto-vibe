"""Password hashing and opaque session token helpers."""
import hashlib
import secrets

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerifyMismatchError

# OWASP-aligned Argon2id parameters (memory_cost is in KiB, ~19 MiB).
_ph = PasswordHasher(time_cost=2, memory_cost=19456, parallelism=1)

# Precomputed hash used to equalize timing when a username does not exist.
_DUMMY_HASH = _ph.hash(secrets.token_urlsafe(32))


def hash_password(password: str) -> str:
    return _ph.hash(password)


def verify_password(stored_hash: str, password: str) -> bool:
    try:
        return _ph.verify(stored_hash, password)
    except (VerifyMismatchError, InvalidHashError):
        return False


def burn_verification_time(password: str) -> None:
    """Perform a dummy verification so unknown-user logins take similar time."""
    try:
        _ph.verify(_DUMMY_HASH, password)
    except (VerifyMismatchError, InvalidHashError):
        pass


def new_session_token() -> str:
    return secrets.token_urlsafe(32)


def session_key(token: str) -> str:
    """Redis key derived from SHA-256 of the token, so Redis never holds raw tokens."""
    return "session:" + hashlib.sha256(token.encode("utf-8")).hexdigest()
