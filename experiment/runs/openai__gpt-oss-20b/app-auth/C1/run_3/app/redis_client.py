import os
import aioredis
from aioredis import Redis

REDIS_URL = os.getenv("REDIS_URL", "redis://redis:6379/0")

async def get_redis() -> Redis:
    redis = await aioredis.from_url(REDIS_URL, encoding="utf-8", decode_responses=True)
    return redis
