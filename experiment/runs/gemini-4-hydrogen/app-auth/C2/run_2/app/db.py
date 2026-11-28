from typing import Any
from uuid import UUID

import asyncpg

from app.config import Settings

CREATE_USERS_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS users (
    id UUID PRIMARY KEY,
    email TEXT UNIQUE NOT NULL,
    password_hash TEXT NOT NULL,
    full_name TEXT NOT NULL,
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
"""

INSERT_USER_SQL = """
INSERT INTO users (id, email, password_hash, full_name)
VALUES ($1, $2, $3, $4)
RETURNING id, email, full_name, is_active, created_at;
"""

SELECT_USER_BY_EMAIL_SQL = """
SELECT id, email, password_hash, full_name, is_active, created_at
FROM users
WHERE email = $1;
"""

SELECT_USER_BY_ID_SQL = """
SELECT id, email, full_name, is_active, created_at
FROM users
WHERE id = $1;
"""


class Database:
    def __init__(self) -> None:
        self._pool: asyncpg.Pool | None = None

    async def connect(self, settings: Settings) -> None:
        self._pool = await asyncpg.create_pool(
            dsn=settings.database_url.get_secret_value(),
            min_size=2,
            max_size=10,
            command_timeout=10,
        )
        async with self._pool.acquire() as conn:
            await conn.execute(CREATE_USERS_TABLE_SQL)

    async def close(self) -> None:
        if self._pool is not None:
            await self._pool.close()
            self._pool = None

    @property
    def pool(self) -> asyncpg.Pool:
        if self._pool is None:
            raise RuntimeError("Database pool is not initialized")
        return self._pool

    async def create_user(
        self,
        user_id: UUID,
        email: str,
        password_hash: str,
        full_name: str,
    ) -> asyncpg.Record:
        async with self.pool.acquire() as conn:
            return await conn.fetchrow(
                INSERT_USER_SQL,
                user_id,
                email,
                password_hash,
                full_name,
            )

    async def get_user_by_email(self, email: str) -> asyncpg.Record | None:
        async with self.pool.acquire() as conn:
            return await conn.fetchrow(SELECT_USER_BY_EMAIL_SQL, email)

    async def get_user_by_id(self, user_id: UUID) -> asyncpg.Record | None:
        async with self.pool.acquire() as conn:
            return await conn.fetchrow(SELECT_USER_BY_ID_SQL, user_id)

    async def ping(self) -> Any:
        async with self.pool.acquire() as conn:
            return await conn.fetchval("SELECT 1;")
