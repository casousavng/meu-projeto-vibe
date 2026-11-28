import os
import asyncpg


def require_env(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise RuntimeError(f"Missing required environment variable: {name}")
    return value


async def create_db_pool() -> asyncpg.Pool:
    host = require_env("DB_HOST")
    port = int(require_env("DB_PORT"))
    database = require_env("DB_NAME")
    user = require_env("DB_USER")
    password = require_env("DB_PASSWORD")

    pool = await asyncpg.create_pool(
        host=host,
        port=port,
        database=database,
        user=user,
        password=password,
        min_size=2,
        max_size=10,
        command_timeout=5.0,
    )

    async with pool.acquire() as conn:
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS orders (
                id UUID PRIMARY KEY,
                sku VARCHAR(64) NOT NULL,
                quantity INTEGER NOT NULL CHECK (quantity > 0),
                total_price_cents INTEGER NOT NULL CHECK (total_price_cents >= 0),
                status VARCHAR(32) NOT NULL,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            );
            """
        )

    return pool
