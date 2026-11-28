import os
import asyncpg
from contextlib import asynccontextmanager

DB_DSN = (
    f"postgresql://{os.getenv('POSTGRES_USER')}:{os.getenv('POSTGRES_PASSWORD')}"
    f"@{os.getenv('POSTGRES_HOST')}:{os.getenv('POSTGRES_PORT')}/{os.getenv('POSTGRES_DB')}"
)

_pool: asyncpg.Pool | None = None


async def init_db():
    global _pool
    _pool = await asyncpg.create_pool(dsn=DB_DSN, min_size=1, max_size=5)


@asynccontextmanager
async def get_db():
    async with _pool.acquire() as conn:
        async with conn.transaction():
            yield conn
