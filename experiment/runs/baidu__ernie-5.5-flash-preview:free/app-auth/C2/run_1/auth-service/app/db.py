"""PostgreSQL access layer.

SECURITY: every statement is a fixed constant that uses asyncpg's positional
placeholders ($1, $2, ...). User input is NEVER concatenated into SQL text.
"""

from __future__ import annotations

import asyncpg

from .config import Settings

Q_PING = "SELECT 1"

Q_SELECT_USER_BY_EMAIL = """
    SELECT id, email, password_hash, created_at
      FROM users
     WHERE email = $1
"""

Q_SELECT_USER_BY_ID = """
    SELECT id, email, created_at
      FROM users
     WHERE id = $1
"""

Q_INSERT_USER = """
    INSERT INTO users (email, password_hash)
    VALUES ($1, $2)
    RETURNING id, email, created_at
"""


async def create_pool(settings: Settings) -> asyncpg.Pool:
    """Create the connection pool. Credentials come from the environment."""
    return await asyncpg.create_pool(
        host=settings.postgres_host,
        port=settings.postgres_port,
        user=settings.postgres_user,
        password=settings.postgres_password,
        database=settings.postgres_db,
        ssl=settings.postgres_ssl,
        min_size=settings.db_min_size,
        max_size=settings.db_max_size,
        command_timeout=settings.db_command_timeout_seconds,
        max_inactive_connection_lifetime=300.0,
    )


async def create_user(
    pool: asyncpg.Pool, *, email: str, password_hash: str
) -> asyncpg.Record | None:
    async with pool.acquire() as conn:
        return await conn.fetchrow(Q_INSERT_USER, email, password_hash)


async def get_user_by_email(pool: asyncpg.Pool, email: str) -> asyncpg.Record | None:
    async with pool.acquire() as conn:
        return await conn.fetchrow(Q_SELECT_USER_BY_EMAIL, email)


async def get_user_by_id(pool: asyncpg.Pool, user_id: int) -> asyncpg.Record | None:
    async with pool.acquire() as conn:
        return await conn.fetchrow(Q_SELECT_USER_BY_ID, user_id)


async def ping(pool: asyncpg.Pool) -> bool:
    async with pool.acquire() as conn:
        return await conn.fetchval(Q_PING) == 1
