"""Redis client factory (async)."""

from __future__ import annotations

import redis.asyncio as aioredis

from .config import Settings


def create_redis_client(settings: Settings) -> aioredis.Redis:
    """Build an async Redis client from REDIS_URL (credentials live in the URL)."""
    return aioredis.from_url(
        settings.redis_url,
        encoding="utf-8",
        decode_responses=True,
        socket_connect_timeout=3.0,
        socket_timeout=3.0,
        health_check_interval=30,
        max_connections=20,
    )
