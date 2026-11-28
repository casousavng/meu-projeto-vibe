from typing import Any
from uuid import UUID

import asyncpg

from app.config import Settings

CREATE_USERS_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS users (
    id UUID PRIMARY KEY,
    email TEXT NOT NULL UNIQUE,
    full_name TEXT NOT NULL,
    password_hash TEXT NOT NULL,
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
"""

SELECT_USER_BY_EMAIL_SQL = """
SELECT id, email, full_name, password_hash, is_active, created_at
FROM users
WHERE email = $1;
"""

SELECT_USER_BY_ID_SQL = """
SELECT id, email, full_name, is_active, created_at
FROM users
WHERE id = $1;
"""

INSERT_USER_SQL = """
INSERT INTO users (id, email, full_name, password_hash)
VALUES ($1, $2, $3, $4)
RETURNING id, email, full_name, is_active, created_at;
"""


async def create_db_pool(settings: Settings) -> asyncpg.Pool:
    ssl_param: str | bool = settings.POSTGRES_SSL_MODE
    if settings.POSTGRES_SSL_MODE == "disable":
        ssl_param = False

    pool = await asyncpg.create_pool(
        host=settings.POSTGRES_HOST,
        port=settings.POSTGRES_PORT,
        database=settings.POSTGRES_DB,
        user=settings.POSTGRES_USER,
        password=settings.POSTGRES_PASSWORD,
        ssl=ssl_param,
        min_size=2,
        max_size=10,
        command_timeout=10.0,
    )
    return pool


async def init_schema(pool: asyncpg.Pool) -> None:
    async with pool.acquire() as conn:
        await conn.execute(CREATE_USERS_TABLE_SQL)


async def get_user_by_email(pool: asyncpg.Pool, email: str) -> dict[str, Any] | None:
    async with pool.acquire() as conn:
        row = await conn.fetchrow(SELECT_USER_BY_EMAIL_SQL, email)
        return dict(row) if row is not None else None


async def get_user_by_id(pool: asyncpg.Pool, user_id: UUID) -> dict[str, Any] | None:
    async with pool.acquire() as conn:
        row = await conn.fetchrow(SELECT_USER_BY_ID_SQL, user_id)
        return dict(row) if row is not None else None


async def create_user(
    pool: asyncpg.Pool,
    user_id: UUID,
    email: str,
    full_name: str,
    password_hash: str,
) -> dict[str, Any]:
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            INSERT_USER_SQL,
            user_id,
            email,
            full_name,
            password_hash,
        )
        return dict(row)
