import asyncio
import hashlib
import secrets

import bcrypt

from app.config import get_settings


def _hash_sync(password: str) -> str:
    rounds = get_settings().bcrypt_rounds
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt(rounds=rounds)).decode("utf-8")


def _verify_sync(password: str, hashed: str) -> bool:
    return bcrypt.checkpw(password.encode("utf-8"), hashed.encode("utf-8"))


async def hash_password(password: str) -> str:
    # bcrypt is CPU-bound; keep it off the event loop.
    return await asyncio.to_thread(_hash_sync, password)


async def verify_password(password: str, hashed: str) -> bool:
    return await asyncio.to_thread(_verify_sync, password, hashed)


# Used to equalize response timing when the email does not exist,
# preventing account enumeration via timing differences.
DUMMY_HASH = bcrypt.hashpw(b"dummy-password", bcrypt.gensalt(rounds=12)).decode("utf-8")


def generate_token() -> str:
    return secrets.token_urlsafe(32)


def token_hash(token: str) -> str:
    # Only hashes of tokens are stored in Redis, so a Redis dump cannot be replayed.
    return hashlib.sha256(token.encode("utf-8")).hexdigest()
