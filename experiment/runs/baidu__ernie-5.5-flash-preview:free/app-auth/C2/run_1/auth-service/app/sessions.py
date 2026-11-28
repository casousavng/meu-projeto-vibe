"""Redis-backed session and rate-limit helpers.

Keys:
  auth:session:<jti>          -> user_id            (TTL = access token TTL)
  auth:user_sessions:<user_id> -> ZSET jti -> exp   (for bulk revocation)
  auth:rl:<bucket>            -> counter            (TTL = window)
"""

from __future__ import annotations

import time
import uuid

import redis.asyncio as aioredis

SESSION_PREFIX = "auth:session:"
USER_SESSIONS_PREFIX = "auth:user_sessions:"
RATE_LIMIT_PREFIX = "auth:rl:"


async def create_session(
    redis: aioredis.Redis, *, user_id: str, ttl_seconds: int
) -> str:
    """Persist a new session and return its unique id (jti)."""
    jti = uuid.uuid4().hex
    now = int(time.time())
    key = f"{SESSION_PREFIX}{jti}"
    await redis.set(key, user_id, ex=ttl_seconds)
    user_key = f"{USER_SESSIONS_PREFIX}{user_id}"
    await redis.zadd(user_key, {jti: now + ttl_seconds})
    # Opportunistic cleanup of expired members.
    await redis.zremrangebyscore(user_key, "-inf", now)
    return jti


async def is_session_active(redis: aioredis.Redis, jti: str) -> bool:
    return bool(await redis.exists(f"{SESSION_PREFIX}{jti}"))


async def revoke_session(redis: aioredis.Redis, jti: str) -> None:
    await redis.delete(f"{SESSION_PREFIX}{jti}")


async def revoke_all_sessions(redis: aioredis.Redis, user_id: str) -> int:
    """Revoke every session belonging to a user. Returns the number revoked."""
    user_key = f"{USER_SESSIONS_PREFIX}{user_id}"
    jtis = await redis.zrange(user_key, 0, -1)
    if jtis:
        await redis.delete(*[f"{SESSION_PREFIX}{jti}" for jti in jtis])
    return int(await redis.delete(user_key))


async def hit_rate_limit(
    redis: aioredis.Redis, *, key: str, limit: int, window_seconds: int
) -> tuple[bool, int]:
    """Fixed-window counter. Returns (allowed, current_count)."""
    redis_key = f"{RATE_LIMIT_PREFIX}{key}"
    async with redis.pipeline(transaction=True) as pipe:
        pipe.incr(redis_key)
        pipe.expire(redis_key, window_seconds, nx=True)
        results = await pipe.execute()
    count = int(results[0])
    return count <= limit, count
