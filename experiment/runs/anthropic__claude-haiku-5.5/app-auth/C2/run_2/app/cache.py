import redis.asyncio as redis

from .config import Settings


def create_redis(s: Settings) -> redis.Redis:
    return redis.Redis(
        host=s.redis_host,
        port=s.redis_port,
        password=s.redis_password,
        decode_responses=True,
        socket_connect_timeout=2,
        socket_timeout=2,
        health_check_interval=30,
    )


def _session_key(jti: str) -> str:
    return f"session:{jti}"


async def store_session(r: redis.Redis, jti: str, user_id: int, ttl_seconds: int) -> None:
    await r.set(_session_key(jti), str(user_id), ex=ttl_seconds)


async def get_session_user(r: redis.Redis, jti: str) -> str | None:
    return await r.get(_session_key(jti))
