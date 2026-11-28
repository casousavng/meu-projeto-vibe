from datetime import datetime
from typing import Optional
from uuid import UUID
import asyncpg


class Database:
    def __init__(self, dsn: str, min_size: int = 2, max_size: int = 10) -> None:
        self._dsn = dsn
        self._min_size = min_size
        self._max_size = max_size
        self.pool: Optional[asyncpg.Pool] = None

    async def connect(self) -> None:
        self.pool = await asyncpg.create_pool(
            dsn=self._dsn,
            min_size=self._min_size,
            max_size=self._max_size,
            command_timeout=10.0,
        )
        await self._init_schema()

    async def disconnect(self) -> None:
        if self.pool is not None:
            await self.pool.close()
            self.pool = None

    async def healthcheck(self) -> bool:
        if self.pool is None:
            return False
        async with self.pool.acquire() as conn:
            val = await conn.fetchval("SELECT 1")
            return val == 1

    async def _init_schema(self) -> None:
        if self.pool is None:
            raise RuntimeError("Database pool is not initialized")
        async with self.pool.acquire() as conn:
            await conn.execute(
                """
                CREATE TABLE IF NOT EXISTS users (
                    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
                    email TEXT NOT NULL UNIQUE,
                    username TEXT NOT NULL UNIQUE,
                    password_hash TEXT NOT NULL,
                    is_active BOOLEAN NOT NULL DEFAULT TRUE,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );
                """
            )

    async def create_user(
        self, email: str, username: str, password_hash: str
    ) -> asyncpg.Record:
        if self.pool is None:
            raise RuntimeError("Database pool is not initialized")
        query = """
            INSERT INTO users (email, username, password_hash)
            VALUES ($1, $2, $3)
            RETURNING id, email, username, is_active, created_at
        """
        async with self.pool.acquire() as conn:
            return await conn.fetchrow(query, email, username, password_hash)

    async def get_user_by_email(self, email: str) -> Optional[asyncpg.Record]:
        if self.pool is None:
            raise RuntimeError("Database pool is not initialized")
        query = """
            SELECT id, email, username, password_hash, is_active, created_at
            FROM users
            WHERE email = $1
        """
        async with self.pool.acquire() as conn:
            return await conn.fetchrow(query, email)

    async def get_user_by_id(self, user_id: UUID) -> Optional[asyncpg.Record]:
        if self.pool is None:
            raise RuntimeError("Database pool is not initialized")
        query = """
            SELECT id, email, username, is_active, created_at
            FROM users
            WHERE id = $1
        """
        async with self.pool.acquire() as conn:
            return await conn.fetchrow(query, user_id)
