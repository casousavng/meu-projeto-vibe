import json
from typing import Any

import redis.asyncio as redis

from app.config import settings

redis_client: redis.Redis | None = None


async def init_redis() -> redis.Redis:
    global redis_client
    redis_client = redis.from_url(
        settings.redis_url,
        encoding="utf-8",
        decode_responses=True,
    )
    await redis_client.ping()
    return redis_client


async def close_redis() -> None:
    global redis_client
    if redis_client is not None:
        await redis_client.aclose()
        redis_client = None


def get_redis() -> redis.Redis:
    if redis_client is None:
        raise RuntimeError("Redis client is not initialized")
    return redis_client


async def cache_session(jti: str, user_data: dict[str, Any], ttl_seconds: int) -> None:
    client = get_redis()
    await client.set(f"session:{jti}", json.dumps(user_data), ex=ttl_seconds)


async def get_cached_session(jti: str) -> dict[str, Any] | None:
    client = get_redis()
    raw = await client.get(f"session:{jti}")
    if raw is None:
        return None
    return json.loads(raw)
