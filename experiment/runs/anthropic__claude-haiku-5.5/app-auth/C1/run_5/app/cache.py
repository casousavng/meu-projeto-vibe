from redis.asyncio import Redis

from app.config import get_settings
from app.security import token_hash

settings = get_settings()

redis_client: Redis = Redis.from_url(
    settings.redis_url,
    decode_responses=True,
    socket_connect_timeout=2,
    socket_timeout=2,
    health_check_interval=30,
)

SESSION_PREFIX = "auth:session:"
USER_PREFIX = "auth:user:"


async def store_session(token: str, user_id: str, ttl: int) -> None:
    await redis_client.set(SESSION_PREFIX + token_hash(token), user_id, ex=ttl)


async def get_session_user_id(token: str) -> str | None:
    return await redis_client.get(SESSION_PREFIX + token_hash(token))


async def get_cached_user(user_id: str) -> str | None:
    return await redis_client.get(USER_PREFIX + user_id)


async def cache_user(user_id: str, payload_json: str, ttl: int) -> None:
    await redis_client.set(USER_PREFIX + user_id, payload_json, ex=ttl)


async def invalidate_user(user_id: str) -> None:
    await redis_client.delete(USER_PREFIX + user_id)


async def close() -> None:
    await redis_client.aclose()
