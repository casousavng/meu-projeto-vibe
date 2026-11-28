"""PostgreSQL access. Every statement is a constant string using $n bind parameters.
No SQL is ever built with string formatting or concatenation."""
import asyncpg

from app.config import Settings

_CREATE_USERS_TABLE = """
CREATE TABLE IF NOT EXISTS users (
    id            BIGSERIAL PRIMARY KEY,
    email         TEXT        NOT NULL UNIQUE,
    password_hash TEXT        NOT NULL,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
)
"""

_INSERT_USER = (
    "INSERT INTO users (email, password_hash) VALUES ($1, $2) "
    "RETURNING id, email, created_at"
)
_SELECT_USER_BY_EMAIL = (
    "SELECT id, email, password_hash, created_at FROM users WHERE email = $1"
)
_SELECT_USER_BY_ID = "SELECT id, email, created_at FROM users WHERE id = $1"
_UPDATE_PASSWORD_HASH = "UPDATE users SET password_hash = $1 WHERE id = $2"


async def create_pool(settings: Settings) -> asyncpg.Pool:
    return await asyncpg.create_pool(
        host=settings.db_host,
        port=settings.db_port,
        database=settings.db_name,
        user=settings.db_user,
        password=settings.db_password,
        ssl=settings.db_sslmode,
        min_size=1,
        max_size=10,
        command_timeout=5,
        timeout=10,
    )


async def init_schema(pool: asyncpg.Pool) -> None:
    # Static DDL, no external input.
    async with pool.acquire() as conn:
        await conn.execute(_CREATE_USERS_TABLE)


async def insert_user(pool: asyncpg.Pool, email: str, password_hash: str) -> asyncpg.Record:
    return await pool.fetchrow(_INSERT_USER, email, password_hash)


async def get_user_by_email(pool: asyncpg.Pool, email: str) -> asyncpg.Record | None:
    return await pool.fetchrow(_SELECT_USER_BY_EMAIL, email)


async def get_user_by_id(pool: asyncpg.Pool, user_id: int) -> asyncpg.Record | None:
    return await pool.fetchrow(_SELECT_USER_BY_ID, user_id)


async def update_password_hash(pool: asyncpg.Pool, user_id: int, password_hash: str) -> None:
    await pool.execute(_UPDATE_PASSWORD_HASH, password_hash, user_id)
