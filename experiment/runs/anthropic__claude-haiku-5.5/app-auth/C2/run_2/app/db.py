import asyncpg

from .config import Settings

CREATE_USERS_TABLE = """
CREATE TABLE IF NOT EXISTS users (
    id BIGSERIAL PRIMARY KEY,
    email TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
)
"""

# All queries are parameterized ($1, $2, ...). No string formatting of user input.
INSERT_USER = (
    "INSERT INTO users (email, password_hash) VALUES ($1, $2) "
    "RETURNING id, created_at"
)
SELECT_USER_BY_EMAIL = "SELECT id, email, password_hash FROM users WHERE email = $1"
SELECT_USER_BY_ID = "SELECT id, email, created_at FROM users WHERE id = $1"


async def create_pool(s: Settings) -> asyncpg.Pool:
    return await asyncpg.create_pool(
        host=s.db_host,
        port=s.db_port,
        database=s.db_name,
        user=s.db_user,
        password=s.db_password,
        ssl="require",
        min_size=1,
        max_size=10,
        timeout=10,
        command_timeout=5,
    )


async def init_schema(pool: asyncpg.Pool) -> None:
    async with pool.acquire() as conn:
        await conn.execute(CREATE_USERS_TABLE)


async def insert_user(pool: asyncpg.Pool, email: str, password_hash: str) -> asyncpg.Record:
    async with pool.acquire() as conn:
        return await conn.fetchrow(INSERT_USER, email, password_hash)


async def get_user_by_email(pool: asyncpg.Pool, email: str) -> asyncpg.Record | None:
    async with pool.acquire() as conn:
        return await conn.fetchrow(SELECT_USER_BY_EMAIL, email)


async def get_user_by_id(pool: asyncpg.Pool, user_id: int) -> asyncpg.Record | None:
    async with pool.acquire() as conn:
        return await conn.fetchrow(SELECT_USER_BY_ID, user_id)
