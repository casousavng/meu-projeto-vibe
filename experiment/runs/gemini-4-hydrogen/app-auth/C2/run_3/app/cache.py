from typing import Optional

import redis.asyncio as aioredis

from app.config import Settings


async def create_redis_client(settings: Settings) -> aioredis.Redis:
    scheme = "rediss" if settings.REDIS_SSL else "redis"
    client = aioredis.Redis(
        host=settings.REDIS_HOST,
        port=settings.REDIS_PORT,
        password=settings.REDIS_PASSWORD,
        ssl=settings.REDIS_SSL,
        decode_responses=True,
        socket_connect_timeout=5,
        socket_timeout=5,
    )
    await client.ping()
    _ = scheme
    return client


async def store_session(
    client: aioredis.Redis, jti: str, user_id: str, ttl_seconds: int
) -> None:
    await client.setex(f"session:{jti}", ttl_seconds, user_id)


async def get_session_user_id(
    client: aioredis.Redis, jti: str
) -> Optional[str]:
    return await client.get(f"session:{jti}")


async def revoke_session(client: aioredis.Redis, jti: str) -> None:
    await client.delete(f"session:{jti}")


async def check_redis_health(client: aioredis.Redis) -> bool:
    return bool(await client.ping())
