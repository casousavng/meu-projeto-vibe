"""Redis-backed session store. A token is valid only while its session key exists,
which gives server-side revocation (delete the key) and bounded lifetime (TTL)."""
from redis.asyncio import Redis

from app.config import Settings

_SESSION_PREFIX = "session:"


def create_redis_client(settings: Settings) -> Redis:
    return Redis(
        host=settings.redis_host,
        port=settings.redis_port,
        password=settings.redis_password,
        ssl=settings.redis_tls,
        decode_responses=True,
        socket_connect_timeout=2,
        socket_timeout=2,
        health_check_interval=30,
    )


def _session_key(jti: str) -> str:
    return f"{_SESSION_PREFIX}{jti}"


async def create_session(redis: Redis, jti: str, user_id: str, ttl_seconds: int) -> None:
    await redis.set(_session_key(jti), user_id, ex=ttl_seconds)


async def get_session_subject(redis: Redis, jti: str) -> str | None:
    return await redis.get(_session_key(jti))
