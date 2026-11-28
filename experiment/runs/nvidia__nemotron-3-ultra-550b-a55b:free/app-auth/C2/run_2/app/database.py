import asyncpg
from contextlib import asynccontextmanager
from typing import AsyncGenerator
from app.config import get_settings


class DatabasePool:
    def __init__(self):
        self._pool: asyncpg.Pool | None = None

    async def initialize(self) -> None:
        settings = get_settings()
        self._pool = await asyncpg.create_pool(
            host=settings.database_host,
            port=settings.database_port,
            database=settings.database_name,
            user=settings.database_user,
            password=settings.database_password,
            min_size=2,
            max_size=10,
            command_timeout=60,
        )

    async def close(self) -> None:
        if self._pool:
            await self._pool.close()
            self._pool = None

    @asynccontextmanager
    async def acquire(self) -> AsyncGenerator[asyncpg.Connection, None]:
        if not self._pool:
            raise RuntimeError("Database pool not initialized")
        async with self._pool.acquire() as connection:
            yield connection


db_pool = DatabasePool()


async def get_db_connection() -> AsyncGenerator[asyncpg.Connection, None]:
    async with db_pool.acquire() as conn:
        yield conn
