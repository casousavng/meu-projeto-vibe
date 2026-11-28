import redis.asyncio as aioredis

from app.config import Settings


def create_redis_client(settings: Settings) -> aioredis.Redis:
    return aioredis.from_url(
        settings.redis_url,
        decode_responses=True,
        socket_timeout=5.0,
        socket_connect_timeout=5.0,
    )


async def store_session(
    client: aioredis.Redis,
    jti: str,
    user_id: str,
    ttl_seconds: int,
) -> None:
    await client.setex(f"session:{jti}", ttl_seconds, user_id)


async def get_session_user_id(client: aioredis.Redis, jti: str) -> str | None:
    return await client.get(f"session:{jti}")


async def cache_user_profile(
    client: aioredis.Redis,
    user_id: str,
    profile_json: str,
    ttl_seconds: int = 300,
) -> None:
    await client.setex(f"user_profile:{user_id}", ttl_seconds, profile_json)


async def get_cached_user_profile(
    client: aioredis.Redis,
    user_id: str,
) -> str | None:
    return await client.get(f"user_profile:{user_id}")
