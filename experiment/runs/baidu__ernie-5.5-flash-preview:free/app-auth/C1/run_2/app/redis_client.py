"""Redis-backed session/token cache."""

from __future__ import annotations

import json
from typing import Any

from redis.asyncio import Redis

from .config import get_settings

settings = get_settings()

_client: Redis | None = None


def get_redis() -> Redis:
    """Return a lazily created, process-wide async Redis client."""
    global _client
    if _client is None:
        _client = Redis.from_url(
            settings.redis_url,
            decode_responses=True,
            health_check_interval=30,
        )
    return _client


async def close_redis() -> None:
    global _client
    if _client is not None:
        await _client.aclose()
        _client = None


def _session_key(jti: str) -> str:
    return f"session:{jti}"


def _user_sessions_key(user_id: str) -> str:
    return f"user_sessions:{user_id}"


async def cache_session(jti: str, data: dict[str, Any], ttl_seconds: int) -> None:
    """Store a session record keyed by token id, expiring with the token."""
    await get_redis().set(_session_key(jti), json.dumps(data), ex=ttl_seconds)


async def get_cached_session(jti: str) -> dict[str, Any] | None:
    raw = await get_redis().get(_session_key(jti))
    if raw is None:
        return None
    try:
        return json.loads(raw)
    except json.JSONDecodeError:  # pragma: no cover - corrupt cache entry
        await get_redis().delete(_session_key(jti))
        return None


async def track_session(user_id: str, jti: str) -> None:
    """Record a token id in the per-user set (used for auditing/revocation)."""
    await get_redis().sadd(_user_sessions_key(user_id), jti)


async def drop_session(jti: str, user_id: str) -> None:
    """Revoke a single token id."""
    client = get_redis()
    await client.delete(_session_key(jti))
    await client.srem(_user_sessions_key(user_id), jti)
