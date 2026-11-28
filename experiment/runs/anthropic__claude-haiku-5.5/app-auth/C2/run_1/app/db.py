import asyncpg

from app.config import Settings

# Static DDL only: contains no user-supplied input.
# In production, prefer a migration Job run under a separate DDL-capable role
# and grant the runtime role only SELECT/INSERT/UPDATE on this table.
SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS users (
    id            BIGSERIAL PRIMARY KEY,
    email         VARCHAR(320) NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    display_name  VARCHAR(100),
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);
"""


async def create_pool(settings: Settings) -> asyncpg.Pool:
    pool = await asyncpg.create_pool(
        dsn=settings.database_url.get_secret_value(),
        min_size=1,
        max_size=settings.db_pool_max_size,
        command_timeout=5,
        timeout=10,
    )
    async with pool.acquire() as conn:
        await conn.execute(SCHEMA_SQL)
    return pool
