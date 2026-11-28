import asyncpg

from app.config import Settings

CREATE_PRODUCTS_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS products (
    id SERIAL PRIMARY KEY,
    name VARCHAR(255) NOT NULL,
    description TEXT,
    price NUMERIC(10, 2) NOT NULL CHECK (price > 0),
    stock INTEGER NOT NULL DEFAULT 0 CHECK (stock >= 0),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
"""


async def create_db_pool(settings: Settings) -> asyncpg.Pool:
    pool = await asyncpg.create_pool(
        host=settings.db_host,
        port=settings.db_port,
        database=settings.db_name,
        user=settings.db_user,
        password=settings.db_password,
        ssl=settings.db_ssl,
        min_size=settings.db_pool_min,
        max_size=settings.db_pool_max,
        command_timeout=10.0,
    )
    async with pool.acquire() as conn:
        await conn.execute(CREATE_PRODUCTS_TABLE_SQL)
    return pool
