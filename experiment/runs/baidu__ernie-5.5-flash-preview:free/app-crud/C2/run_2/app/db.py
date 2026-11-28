"""Async PostgreSQL access layer.

Every statement is executed through asyncpg's native parameter binding
(``$1``, ``$2``, ...).  User input is NEVER concatenated into SQL text, which
eliminates the SQL-injection class of bugs by construction.
"""

from __future__ import annotations

import asyncpg

from .config import get_settings

_pool: asyncpg.Pool | None = None


async def get_pool() -> asyncpg.Pool:
    """Lazily create (and reuse) the shared connection pool."""
    global _pool
    if _pool is None:
        s = get_settings()
        _pool = await asyncpg.create_pool(
            host=s.pg_host,
            port=s.pg_port,
            database=s.pg_db,
            user=s.pg_user,
            password=s.pg_password,
            min_size=s.pg_pool_min_size,
            max_size=s.pg_pool_max_size,
            command_timeout=5,
            timeout=5,
        )
    return _pool


async def close_pool() -> None:
    """Drain and close the pool on shutdown."""
    global _pool
    if _pool is not None:
        await _pool.close()
        _pool = None
