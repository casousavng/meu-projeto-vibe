import uuid
from typing import Optional

import asyncpg

from app.config import Settings

CREATE_USERS_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS users (
    id UUID PRIMARY KEY,
    email VARCHAR(320) UNIQUE NOT NULL,
    password_hash TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
"""


async def create_db_pool(settings: Settings) -> asyncpg.Pool:
    pool = await asyncpg.create_pool(
        host=settings.POSTGRES_HOST,
        port=settings.POSTGRES_PORT,
        database=settings.POSTGRES_DB,
        user=settings.POSTGRES_USER,
        password=settings.POSTGRES_PASSWORD,
        min_size=2,
        max_size=10,
        command_timeout=10,
    )
    async with pool.acquire() as conn:
        await conn.execute(CREATE_USERS_TABLE_SQL)
    return pool


async def get_user_by_email(
    pool: asyncpg.Pool, email: str
) -> Optional[asyncpg.Record]:
    async with pool.acquire() as conn:
        return await conn.fetchrow(
            "SELECT id, email, password_hash, created_at FROM users WHERE email = $1",
            email,
        )


async def get_user_by_id(
    pool: asyncpg.Pool, user_id: uuid.UUID
) -> Optional[asyncpg.Record]:
    async with pool.acquire() as conn:
        return await conn.fetchrow(
            "SELECT id, email, created_at FROM users WHERE id = $1",
            user_id,
        )


async def create_user(
    pool: asyncpg.Pool, user_id: uuid.UUID, email: str, password_hash: str
) -> asyncpg.Record:
    async with pool.acquire() as conn:
        return await conn.fetchrow(
            """
            INSERT INTO users (id, email, password_hash)
            VALUES ($1, $2, $3)
            RETURNING id, email, created_at
            """,
            user_id,
            email,
            password_hash,
        )


async def check_db_health(pool: asyncpg.Pool) -> bool:
    async with pool.acquire() as conn:
        result = await conn.fetchval("SELECT 1")
        return result == 1
