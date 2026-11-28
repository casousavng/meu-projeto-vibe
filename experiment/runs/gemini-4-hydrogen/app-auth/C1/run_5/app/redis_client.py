import json

import redis.asyncio as redis

from app.config import settings

redis_client = redis.from_url(settings.redis_url, decode_responses=True)


def _session_key(jti: str) -> str:
    return f"auth:session:{jti}"


def _user_cache_key(user_id: int) -> str:
    return f"auth:user:{user_id}"


async def cache_session(jti: str, user_id: int, email: str, ttl_seconds: int) -> None:
    payload = json.dumps({"user_id": user_id, "email": email})
    await redis_client.setex(_session_key(jti), ttl_seconds, payload)


async def get_session(jti: str) -> dict | None:
    raw = await redis_client.get(_session_key(jti))
    if raw is None:
        return None
    return json.loads(raw)


async def cache_user_profile(user_data: dict, ttl_seconds: int) -> None:
    await redis_client.setex(
        _user_cache_key(user_data["id"]),
        ttl_seconds,
        json.dumps(user_data),
    )


async def get_cached_user_profile(user_id: int) -> dict | None:
    raw = await redis_client.get(_user_cache_key(user_id))
    if raw is None:
        return None
    return json.loads(raw)
