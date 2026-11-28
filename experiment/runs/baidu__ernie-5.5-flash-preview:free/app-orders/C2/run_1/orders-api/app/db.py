"""asyncpg connection pool lifecycle."""

from __future__ import annotations

import ssl as ssl_module

import asyncpg

from .config import Settings

_pool: asyncpg.Pool | None = None


def _ssl_argument(mode: str) -> "bool | ssl_module.SSLContext":
    """Translate the configured sslmode into an asyncpg `ssl` argument."""
    if mode == "disable":
        return False
    if mode == "require":
        return True
    context = ssl_module.create_default_context(purpose=ssl_module.Purpose.SERVER_AUTH)
    if mode == "verify-ca":
        context.check_hostname = False
    return context


async def init_pool(settings: Settings) -> asyncpg.Pool:
    global _pool
    if _pool is None:
        _pool = await asyncpg.create_pool(
            dsn=settings.dsn,
            ssl=_ssl_argument(settings.db_ssl_mode),
            min_size=1,
            max_size=10,
            command_timeout=10,
            timeout=10,
        )
    return _pool


async def close_pool() -> None:
    global _pool
    if _pool is not None:
        await _pool.close()
        _pool = None


def get_pool() -> asyncpg.Pool:
    if _pool is None:
        raise RuntimeError("database pool is not initialised")
    return _pool
