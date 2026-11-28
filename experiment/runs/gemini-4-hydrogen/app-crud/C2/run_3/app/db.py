import os
from contextlib import asynccontextmanager

from psycopg.conninfo import make_conninfo
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool


def _require_env(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise RuntimeError(f"Required environment variable '{name}' is not set.")
    return value


def build_conninfo() -> str:
    return make_conninfo(
        host=_require_env("DB_HOST"),
        port=int(_require_env("DB_PORT")),
        dbname=_require_env("DB_NAME"),
        user=_require_env("DB_USER"),
        password=_require_env("DB_PASSWORD"),
        sslmode=os.environ.get("DB_SSLMODE", "require"),
    )


CREATE_PRODUCTS_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS products (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name VARCHAR(200) NOT NULL,
    description TEXT,
    price NUMERIC(12, 2) NOT NULL CHECK (price > 0),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
"""


def create_pool() -> AsyncConnectionPool:
    return AsyncConnectionPool(
        conninfo=build_conninfo(),
        min_size=1,
        max_size=10,
        open=False,
        kwargs={"row_factory": dict_row},
    )


@asynccontextmanager
async def lifespan_pool(app):
    pool = create_pool()
    await pool.open(wait=True)
    try:
        async with pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(CREATE_PRODUCTS_TABLE_SQL)
            await conn.commit()
        app.state.db_pool = pool
        yield
    finally:
        await pool.close()
