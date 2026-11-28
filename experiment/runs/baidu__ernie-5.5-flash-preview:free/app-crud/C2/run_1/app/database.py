"""Async PostgreSQL access layer.

Every statement is parameterized ($1, $2, ...). User input is never
concatenated into SQL text.
"""

import logging

import asyncpg

from app.config import get_settings

logger = logging.getLogger("products-api.db")

_pool: asyncpg.Pool | None = None


async def get_pool() -> asyncpg.Pool:
    global _pool
    if _pool is None:
        settings = get_settings()
        _pool = await asyncpg.create_pool(
            dsn=settings.database_url,
            min_size=settings.db_min_pool_size,
            max_size=settings.db_max_pool_size,
            command_timeout=settings.db_command_timeout,
            # Disable the prepared-statement cache so the service also works
            # behind PgBouncer in transaction-pooling mode.
            statement_cache_size=0,
        )
    return _pool


async def close_pool() -> None:
    global _pool
    if _pool is not None:
        await _pool.close()
        _pool = None


async def check_connection() -> bool:
    """Lightweight readiness check."""
    try:
        pool = await get_pool()
        async with pool.acquire() as conn:
            await conn.fetchval("SELECT 1")
        return True
    except Exception:  # noqa: BLE001 - readiness must never raise
        logger.warning("database readiness check failed", exc_info=True)
        return False
