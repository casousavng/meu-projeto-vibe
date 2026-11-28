import os
import asyncpg
from contextlib import asynccontextmanager

POSTGRES_HOST = os.getenv("POSTGRES_HOST", "postgres")
POSTGRES_DB = os.getenv("POSTGRES_DB", "appdb")
POSTGRES_USER = os.getenv("POSTGRES_USER")
POSTGRES_PASSWORD = os.getenv("POSTGRES_PASSWORD")

_pool: asyncpg.Pool | None = None

async def init_pool():
    global _pool
    _pool = await asyncpg.create_pool(
        host=POSTGRES_HOST,
        database=POSTGRES_DB,
        user=POSTGRES_USER,
        password=POSTGRES_PASSWORD,
        min_size=1,
        max_size=5,
    )
    # Ensure inventory table exists and seed sample data
    async with _pool.acquire() as conn:
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS inventory (
                product_id SERIAL PRIMARY KEY,
                available_quantity INTEGER NOT NULL
            );
            """
        )
        # Insert a sample product if table empty
        count = await conn.fetchval("SELECT COUNT(*) FROM inventory;")
        if count == 0:
            await conn.execute(
                "INSERT INTO inventory (available_quantity) VALUES (100);"
            )

async def close_pool():
    global _pool
    if _pool:
        await _pool.close()

@asynccontextmanager
async def get_connection():
    async with _pool.acquire() as conn:
        async with conn.transaction():
            yield conn
