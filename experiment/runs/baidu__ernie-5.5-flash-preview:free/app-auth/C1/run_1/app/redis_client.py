"""Redis-backed session and token store.

Keys
----
auth:session:<access_jti>  -> {"user_id", "session_id", "refresh_jti"}  TTL = access TTL
auth:refresh:<refresh_jti> -> {"user_id", "session_id", "access_jti"}  TTL = refresh TTL

Deleting a key revokes the corresponding token immediately, which is why the
session store is the source of truth for "is this token still valid?".
"""

from __future__ import annotations

import json
from typing import Any

from redis.asyncio import ConnectionPool, Redis

from app.config import get_settings

settings = get_settings()

SESSION_PREFIX = "auth:session:"
REFRESH_PREFIX = "auth:refresh:"

_pool: ConnectionPool | None = None
_client: Redis | None = None


def get_redis() -> Redis:
    """Process-wide lazily created async Redis client."""
    global _pool, _client
    if _client is None:
        _pool = ConnectionPool.from_url(
            settings.redis_url,
            max_connections=settings.redis_max_connections,
            decode_responses=True,
        )
        _client = Redis(connection_pool=_pool)
    return _client


async def close_redis() -> None:
    global _pool, _client
    if _client is not None:
        await _client.aclose()
        _client = None
    if _pool is not None:
        await _pool.disconnect()
        _pool = None


# --------------------------------------------------------------------------- #
# sessions (access tokens)
# --------------------------------------------------------------------------- #
async def store_session(
    jti: str, *, user_id: str, session_id: str, refresh_jti: str, ttl_seconds: int
) -> None:
    payload = json.dumps(
        {"user_id": user_id, "session_id": session_id, "refresh_jti": refresh_jti}
    )
    await get_redis().setex(f"{SESSION_PREFIX}{jti}", ttl_seconds, payload)


async def load_session(jti: str) -> dict[str, Any] | None:
    raw = await get_redis().get(f"{SESSION_PREFIX}{jti}")
    return json.loads(raw) if raw else None


async def touch_session(jti: str, ttl_seconds: int) -> None:
    """Sliding expiration: an actively used session keeps living."""
    await get_redis().expire(f"{SESSION_PREFIX}{jti}", ttl_seconds)


async def delete_session(jti: str) -> None:
    await get_redis().delete(f"{SESSION_PREFIX}{jti}")


# --------------------------------------------------------------------------- #
# refresh tokens
# --------------------------------------------------------------------------- #
async def store_refresh(
    jti: str, *, user_id: str, session_id: str, access_jti: str, ttl_seconds: int
) -> None:
    payload = json.dumps(
        {"user_id": user_id, "session_id": session_id, "access_jti": access_jti}
    )
    await get_redis().setex(f"{REFRESH_PREFIX}{jti}", ttl_seconds, payload)


async def consume_refresh(jti: str) -> dict[str, Any] | None:
    """Atomically read-and-delete, so a refresh token can never be replayed."""
    raw = await get_redis().getdel(f"{REFRESH_PREFIX}{jti}")
    return json.loads(raw) if raw else None


async def delete_refresh(jti: str) -> None:
    await get_redis().delete(f"{REFRESH_PREFIX}{jti}")
