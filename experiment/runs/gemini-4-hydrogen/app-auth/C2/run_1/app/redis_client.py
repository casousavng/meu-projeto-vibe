import json
from typing import Any
from uuid import UUID

import redis.asyncio as redis

from app.config import Settings


def create_redis_client(settings: Settings) -> redis.Redis:
    return redis.Redis(
        host=settings.REDIS_HOST,
        port=settings.REDIS_PORT,
        password=settings.REDIS_PASSWORD,
        ssl=settings.REDIS_SSL,
        decode_responses=True,
        socket_timeout=5.0,
        socket_connect_timeout=5.0,
    )


async def store_session(
    client: redis.Redis,
    jti: str,
    user_id: UUID,
    ttl_seconds: int,
) -> None:
    await client.set(f"session:{jti}", str(user_id), ex=ttl_seconds)


async def verify_session(
    client: redis.Redis,
    jti: str,
    user_id: UUID,
) -> bool:
    stored_user_id = await client.get(f"session:{jti}")
    return stored_user_id is not None and stored_user_id == str(user_id)


async def cache_user_profile(
    client: redis.Redis,
    user: dict[str, Any],
    ttl_seconds: int,
) -> None:
    payload = {
        "id": str(user["id"]),
        "email": user["email"],
        "full_name": user["full_name"],
        "is_active": bool(user["is_active"]),
        "created_at": user["created_at"].isoformat()
        if hasattr(user["created_at"], "isoformat")
        else str(user["created_at"]),
    }
    await client.set(f"user:{user['id']}", json.dumps(payload), ex=ttl_seconds)


async def get_cached_user_profile(
    client: redis.Redis,
    user_id: UUID,
) -> dict[str, Any] | None:
    raw = await client.get(f"user:{user_id}")
    if raw is None:
        return None
    return json.loads(raw)
