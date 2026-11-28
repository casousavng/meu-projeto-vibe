import os
from contextlib import asynccontextmanager
from typing import AsyncIterator

from fastapi import FastAPI, HTTPException, status
from pydantic import BaseModel, Field
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool


def required_env(name: str) -> str:
    value = os.getenv(name)
    if not value:
        raise RuntimeError(f"Required environment variable is missing: {name}")
    return value


def database_config() -> dict[str, str]:
    return {
        "host": required_env("DB_HOST"),
        "port": os.getenv("DB_PORT", "5432"),
        "dbname": required_env("DB_NAME"),
        "user": required_env("DB_USER"),
        "password": required_env("DB_PASSWORD"),
    }


pool = ConnectionPool(
    conninfo="",
    kwargs=database_config(),
    min_size=1,
    max_size=10,
    open=False,
)


class ProductCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=2000)
    price_cents: int = Field(ge=0, le=100_000_000)


class Product(ProductCreate):
    id: int


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    pool.open()
    pool.wait()

    # Static DDL is intentionally fixed. All user-controlled values use
    # parameterized queries below.
    with pool.connection() as connection:
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS products (
                id BIGSERIAL PRIMARY KEY,
                name VARCHAR(200) NOT NULL,
                description VARCHAR(2000),
                price_cents INTEGER NOT NULL CHECK (price_cents >= 0),
                created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        connection.commit()

    try:
        yield
    finally:
        pool.close()


app = FastAPI(
    title="Products API",
    docs_url=None,
    redoc_url=None,
    lifespan=lifespan,
)


@app.get("/healthz", include_in_schema=False)
def healthz() -> dict[str, str]:
    with pool.connection() as connection:
        connection.execute("SELECT 1")
    return {"status": "ok"}


@app.get("/products/{product_id}", response_model=Product)
def get_product(product_id: int) -> Product:
    with pool.connection() as connection:
        row = connection.execute(
            """
            SELECT id, name, description, price_cents
            FROM products
            WHERE id = %s
            """,
            (product_id,),
        ).fetchone()

    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Product not found",
        )

    return Product.model_validate(row)


@app.post(
    "/products",
    response_model=Product,
    status_code=status.HTTP_201_CREATED,
)
def create_product(product: ProductCreate) -> Product:
    with pool.connection() as connection:
        row = connection.execute(
            """
            INSERT INTO products (name, description, price_cents)
            VALUES (%s, %s, %s)
            RETURNING id, name, description, price_cents
            """,
            (product.name, product.description, product.price_cents),
            row_factory=dict_row,
        ).fetchone()
        connection.commit()

    return Product.model_validate(row)
