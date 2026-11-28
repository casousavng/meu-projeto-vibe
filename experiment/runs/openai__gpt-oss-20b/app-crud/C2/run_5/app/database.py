import os
import asyncpg
from typing import Optional

_pool: Optional[asyncpg.Pool] = None

async def init_db() -> None:
    global _pool
    if _pool is None:
        db_url = os.getenv("DB_URL")
        if not db_url:
            raise RuntimeError("DB_URL environment variable not set")
        _pool = await asyncpg.create_pool(dsn=db_url, min_size=1, max_size=10)

def get_pool() -> asyncpg.Pool:
    if _pool is None:
        raise RuntimeError("Database pool not initialized")
    return _pool
