"""asyncpg connection pool.

Every query in this service is issued through asyncpg's positional
parameter binding ($1, $2, ...). String interpolation into SQL is never used.
"""

from __future__ import annotations

import logging

import asyncpg

from .config import get_settings

logger = logging.getLogger("orders-api.db")

_pool: asyncpg.Pool | None = None


async def init_pool() -> None:
    global _pool
    settings = get_settings()
    _pool = await asyncpg.create_pool(
        dsn=settings.database_url.get_secret_value(),
        min_size=settings.db_pool_min_size,
        max_size=settings.db_pool_max_size,
        command_timeout=10,
        max_inactive_connection_lifetime=300,
        server_settings={"application_name": "orders-api"},
    )
    logger.info("database pool initialised")


async def close_pool() -> None:
    global _pool
    if _pool is not None:
        await _pool.close()
        _pool = None
        logger.info("database pool closed")


def get_pool() -> asyncpg.Pool:
    if _pool is None:
        raise RuntimeError("database pool has not been initialised")
    return _pool
