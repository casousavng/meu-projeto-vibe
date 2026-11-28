from redis.asyncio import ConnectionPool, Redis

from app.config import settings

redis_pool = ConnectionPool.from_url(
    settings.REDIS_URL,
    decode_responses=True,
    max_connections=20,
)


def get_redis() -> Redis:
    return Redis(connection_pool=redis_pool)


async def close_redis() -> None:
    await redis_pool.disconnect()
