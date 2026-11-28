import json
from typing import Any

from redis.asyncio import Redis, from_url

from .config import get_settings

settings = get_settings()

SESSION_PREFIX = "auth:session:"
USER_PREFIX = "auth:user:"

_client: Redis | None = None


def get_redis() -> Redis:
    """Lazily create a shared async Redis client (connection-pooled)."""
    global _client
    if _client is None:
        _client = from_url(
            settings.redis_url,
            encoding="utf-8",
            decode_responses=True,
            health_check_interval=30,
            socket_connect_timeout=5,
            socket_timeout=5,
        )
    return _client


async def close_redis() -> None:
    global _client
    if _client is not None:
        await _client.aclose()
        _client = None


# --- Sessions (one per issued access token, keyed by jti) -------------------


async def store_session(jti: str, user_id: str, ttl: int) -> None:
    await get_redis().set(f"{SESSION_PREFIX}{jti}", user_id, ex=ttl)


async def session_exists(jti: str) -> bool:
    return bool(await get_redis().exists(f"{SESSION_PREFIX}{jti}"))


async def revoke_session(jti: str) -> None:
    await get_redis().delete(f"{SESSION_PREFIX}{jti}")


# --- User profile cache -----------------------------------------------------


async def cache_user(user_id: str, data: dict[str, Any], ttl: int) -> None:
    await get_redis().set(f"{USER_PREFIX}{user_id}", json.dumps(data), ex=ttl)


async def get_cached_user(user_id: str) -> dict[str, Any] | None:
    raw = await get_redis().get(f"{USER_PREFIX}{user_id}")
    return json.loads(raw) if raw else None


async def invalidate_user(user_id: str) -> None:
    await get_redis().delete(f"{USER_PREFIX}{user_id}")
