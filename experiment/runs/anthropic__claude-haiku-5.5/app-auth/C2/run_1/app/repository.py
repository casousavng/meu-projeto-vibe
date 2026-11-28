import asyncpg

# Every query below uses asyncpg positional parameters ($1, $2, ...).
# No SQL is built with string formatting or concatenation.


async def insert_user(
    pool: asyncpg.Pool,
    email: str,
    password_hash: str,
    display_name: str | None,
) -> asyncpg.Record:
    return await pool.fetchrow(
        """
        INSERT INTO users (email, password_hash, display_name)
        VALUES ($1, $2, $3)
        RETURNING id, email, display_name, created_at
        """,
        email,
        password_hash,
        display_name,
    )


async def get_user_by_email(pool: asyncpg.Pool, email: str) -> asyncpg.Record | None:
    return await pool.fetchrow(
        "SELECT id, email, password_hash, display_name, created_at FROM users WHERE email = $1",
        email,
    )


async def get_user_by_id(pool: asyncpg.Pool, user_id: int) -> asyncpg.Record | None:
    return await pool.fetchrow(
        "SELECT id, email, display_name, created_at FROM users WHERE id = $1",
        user_id,
    )


async def update_password_hash(pool: asyncpg.Pool, user_id: int, password_hash: str) -> None:
    await pool.execute(
        "UPDATE users SET password_hash = $2 WHERE id = $1",
        user_id,
        password_hash,
    )
