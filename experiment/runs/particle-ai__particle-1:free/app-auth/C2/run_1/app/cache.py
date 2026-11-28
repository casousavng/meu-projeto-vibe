"""Redis-backed session store and rate limiter."""

from __future__ import annotations

import redis.asyncio as aioredis

from .config import get_settings

_client: aioredis.Redis | None = None


def connect() -> None:
    global _client
    settings = get_settings()
    _client = aioredis.from_url(
        settings.redis_url.get_secret_value(),
        encoding="utf-8",
        decode_responses=True,
        socket_connect_timeout=5,
        socket_timeout=5,
        health_check_interval=30,
    )


async def disconnect() -> None:
    global _client
    if _client is not None:
        await _client.aclose()
        _client = None


def client() -> aioredis.Redis:
    if _client is None:
        raise RuntimeError("redis client is not initialised")
    return _client


async def store_session(jti: str, user_id: str, ttl_seconds: int) -> None:
    """Persist the token id so the token can be revoked before it expires."""
    await client().set(f"session:{jti}", user_id, ex=ttl_seconds)


async def session_exists(jti: str) -> bool:
    return bool(await client().exists(f"session:{jti}"))


async def revoke_session(jti: str) -> None:
    await client().delete(f"session:{jti}")


async def hit_rate_limit(key: str, limit: int, window_seconds: int) -> bool:
    """Fixed-window counter. Returns True when the caller is still under limit."""
    pipe = client().pipeline()
    pipe.incr(key)
    pipe.expire(key, window_seconds, nx=True)
    count, _ = await pipe.execute()
    return int(count) <= limit
