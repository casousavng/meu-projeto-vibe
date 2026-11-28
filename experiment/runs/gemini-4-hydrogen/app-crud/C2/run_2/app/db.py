import os
from typing import Optional

import asyncpg

from app.models import ProductCreate, ProductResponse


def _require_env(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise RuntimeError(f"Required environment variable '{name}' is not set.")
    return value


async def create_db_pool() -> asyncpg.Pool:
    host = _require_env("DB_HOST")
    port = int(os.environ.get("DB_PORT", "5432"))
    database = _require_env("DB_NAME")
    user = _require_env("DB_USER")
    password = _require_env("DB_PASSWORD")
    ssl_mode = os.environ.get("DB_SSL_MODE", "require")

    pool = await asyncpg.create_pool(
        host=host,
        port=port,
        database=database,
        user=user,
        password=password,
        ssl=ssl_mode if ssl_mode != "disable" else False,
        min_size=2,
        max_size=10,
        command_timeout=10.0,
    )

    async with pool.acquire() as conn:
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS products (
                id SERIAL PRIMARY KEY,
                name VARCHAR(255) NOT NULL,
                description TEXT,
                price NUMERIC(12, 2) NOT NULL CHECK (price > 0),
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            );
            """
        )

    return pool


async def get_product_by_id(
    pool: asyncpg.Pool, product_id: int
) -> Optional[ProductResponse]:
    row = await pool.fetchrow(
        """
        SELECT id, name, description, price, created_at
        FROM products
        WHERE id = $1
        """,
        product_id,
    )
    if row is None:
        return None
    return ProductResponse(**dict(row))


async def create_product(
    pool: asyncpg.Pool, product: ProductCreate
) -> ProductResponse:
    row = await pool.fetchrow(
        """
        INSERT INTO products (name, description, price)
        VALUES ($1, $2, $3)
        RETURNING id, name, description, price, created_at
        """,
        product.name,
        product.description,
        product.price,
    )
    return ProductResponse(**dict(row))
