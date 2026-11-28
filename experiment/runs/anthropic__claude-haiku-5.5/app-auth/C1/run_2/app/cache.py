import json
from typing import Any

from redis.asyncio import Redis

SESSION_PREFIX = "session:"
USER_PREFIX = "user:"


async def store_session(redis: Redis, session_id: str, user_id: str, ttl: int) -> None:
    await redis.set(f"{SESSION_PREFIX}{session_id}", user_id, ex=ttl)


async def get_session_user_id(redis: Redis, session_id: str) -> str | None:
    return await redis.get(f"{SESSION_PREFIX}{session_id}")


async def get_cached_user(redis: Redis, user_id: str) -> dict[str, Any] | None:
    raw = await redis.get(f"{USER_PREFIX}{user_id}")
    return json.loads(raw) if raw else None


async def cache_user(redis: Redis, user_id: str, data: dict[str, Any], ttl: int) -> None:
    await redis.set(f"{USER_PREFIX}{user_id}", json.dumps(data), ex=ttl)


async def invalidate_user(redis: Redis, user_id: str) -> None:
    await redis.delete(f"{USER_PREFIX}{user_id}")
