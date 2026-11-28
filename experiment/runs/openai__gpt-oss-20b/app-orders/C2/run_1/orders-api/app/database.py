import os
import asyncpg
from typing import Optional

DB_HOST = os.getenv("DB_HOST", "postgres")
DB_PORT = int(os.getenv("DB_PORT", "5432"))
DB_USER = os.getenv("DB_USER")
DB_PASSWORD = os.getenv("DB_PASSWORD")
DB_NAME = os.getenv("DB_NAME", "ordersdb")

_pool: Optional[asyncpg.pool.Pool] = None

async def init_db():
    global _pool
    _pool = await asyncpg.create_pool(
        host=DB_HOST,
        port=DB_PORT,
        user=DB_USER,
        password=DB_PASSWORD,
        database=DB_NAME,
        min_size=1,
        max_size=10,
    )

async def get_pool() -> asyncpg.pool.Pool:
    if _pool is None:
        await init_db()
    return _pool
