from redis.asyncio import Redis

from app.config import Settings


def create_redis(settings: Settings) -> Redis:
    return Redis.from_url(
        settings.redis_url.get_secret_value(),
        decode_responses=True,
        socket_connect_timeout=2,
        socket_timeout=2,
        health_check_interval=30,
    )


def session_key(jti: str) -> str:
    return f"session:{jti}"


def user_key(user_id: int) -> str:
    return f"user:{user_id}"
