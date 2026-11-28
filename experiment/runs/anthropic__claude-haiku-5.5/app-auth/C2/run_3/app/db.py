"""PostgreSQL access. Every statement uses bind parameters ($1, $2, ...); no string formatting of user input."""
import asyncpg

_DDL_USERS = """
CREATE TABLE IF NOT EXISTS users (
    id            BIGSERIAL PRIMARY KEY,
    username      VARCHAR(64) NOT NULL UNIQUE,
    password_hash TEXT        NOT NULL,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
)
"""


async def create_pool(dsn: str) -> asyncpg.Pool:
    pool = await asyncpg.create_pool(
        dsn=dsn,
        min_size=1,
        max_size=10,
        command_timeout=10,
    )
    async with pool.acquire() as conn:
        await conn.execute(_DDL_USERS)  # static DDL, no user input
    return pool


async def insert_user(pool: asyncpg.Pool, username: str, password_hash: str) -> asyncpg.Record:
    return await pool.fetchrow(
        "INSERT INTO users (username, password_hash) VALUES ($1, $2) "
        "RETURNING id, username, created_at",
        username,
        password_hash,
    )


async def get_user_by_username(pool: asyncpg.Pool, username: str) -> asyncpg.Record | None:
    return await pool.fetchrow(
        "SELECT id, username, password_hash FROM users WHERE username = $1",
        username,
    )


async def get_user_by_id(pool: asyncpg.Pool, user_id: int) -> asyncpg.Record | None:
    return await pool.fetchrow(
        "SELECT id, username, created_at FROM users WHERE id = $1",
        user_id,
    )
