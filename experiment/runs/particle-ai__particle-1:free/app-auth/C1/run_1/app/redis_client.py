"""Shared async Redis connection pool."""

from redis.asyncio import ConnectionPool, Redis

from .config import get_settings

settings = get_settings()

redis_pool: ConnectionPool = ConnectionPool.from_url(
    settings.redis_url,
    decode_responses=True,
    max_connections=settings.redis_max_connections,
    health_check_interval=30,
)


def get_redis() -> Redis:
    """FastAPI dependency returning a Redis client bound to the shared pool."""
    return Redis(connection_pool=redis_pool)


# Key helpers -------------------------------------------------------------
def session_key(jti: str) -> str:
    return f"session:{jti}"


def user_cache_key(user_id: str) -> str:
    return f"user:{user_id}"


def login_attempts_key(email: str) -> str:
    return f"login_attempts:{email}"
