from typing import Any
from uuid import UUID

import asyncpg

from app.config import Settings


async def create_db_pool(settings: Settings) -> asyncpg.Pool:
    return await asyncpg.create_pool(
        dsn=settings.postgres_dsn,
        min_size=2,
        max_size=10,
        command_timeout=10.0,
    )


async def init_db(pool: asyncpg.Pool) -> None:
    async with pool.acquire() as conn:
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS users (
                id UUID PRIMARY KEY,
                email TEXT UNIQUE NOT NULL,
                hashed_password TEXT NOT NULL,
                full_name TEXT NOT NULL,
                is_active BOOLEAN NOT NULL DEFAULT TRUE,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            );
            """
        )


async def create_user(
    pool: asyncpg.Pool,
    user_id: UUID,
    email: str,
    hashed_password: str,
    full_name: str,
) -> dict[str, Any]:
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            """
            INSERT INTO users (id, email, hashed_password, full_name)
            VALUES ($1, $2, $3, $4)
            RETURNING id, email, full_name, is_active, created_at;
            """,
            user_id,
            email.lower().strip(),
            hashed_password,
            full_name.strip(),
        )
    return dict(row)


async def get_user_by_email(pool: asyncpg.Pool, email: str) -> dict[str, Any] | None:
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            """
            SELECT id, email, hashed_password, full_name, is_active, created_at
            FROM users
            WHERE email = $1;
            """,
            email.lower().strip(),
        )
    return dict(row) if row is not None else None


async def get_user_by_id(pool: asyncpg.Pool, user_id: UUID) -> dict[str, Any] | None:
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            """
            SELECT id, email, full_name, is_active, created_at
            FROM users
            WHERE id = $1;
            """,
            user_id,
        )
    return dict(row) if row is not None else None
