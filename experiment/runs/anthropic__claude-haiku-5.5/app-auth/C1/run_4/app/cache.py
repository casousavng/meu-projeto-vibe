import json

from redis.asyncio import Redis

from .config import get_settings

settings = get_settings()
redis = Redis.from_url(settings.redis_url, decode_responses=True)


def _session_key(jti: str) -> str:
    return f"session:{jti}"


def _user_key(user_id: int) -> str:
    return f"user:{user_id}"


async def store_session(jti: str, user_id: int, ttl: int) -> None:
    await redis.set(_session_key(jti), str(user_id), ex=ttl)


async def get_session_user_id(jti: str) -> int | None:
    value = await redis.get(_session_key(jti))
    return int(value) if value is not None else None


async def get_cached_user(user_id: int) -> dict | None:
    raw = await redis.get(_user_key(user_id))
    return json.loads(raw) if raw else None


async def cache_user(user_id: int, data: dict) -> None:
    await redis.set(_user_key(user_id), json.dumps(data), ex=settings.user_cache_ttl_seconds)
