import os
from contextlib import contextmanager
from typing import Generator

import psycopg
from fastapi import FastAPI, HTTPException, status
from pydantic import BaseModel, Field


def required_env(name: str) -> str:
    value = os.getenv(name)
    if not value:
        raise RuntimeError(f"Required environment variable is missing: {name}")
    return value


DB_HOST = required_env("DB_HOST")
DB_PORT = os.getenv("DB_PORT", "5432")
DB_NAME = required_env("DB_NAME")
DB_USER = required_env("DB_USER")
DB_PASSWORD = required_env("DB_PASSWORD")

DATABASE_URL = (
    f"host={DB_HOST} port={DB_PORT} dbname={DB_NAME} "
    f"user={DB_USER} password={DB_PASSWORD} connect_timeout=5"
)

app = FastAPI(title="Product Service", version="1.0.0")


class ProductCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=2000)
    price_cents: int = Field(ge=0, le=100_000_000)


class Product(ProductCreate):
    id: int


@contextmanager
def get_connection() -> Generator[psycopg.Connection, None, None]:
    connection = psycopg.connect(DATABASE_URL)
    try:
        yield connection
    finally:
        connection.close()


@app.on_event("startup")
def initialize_database() -> None:
    with get_connection() as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS products (
                    id BIGSERIAL PRIMARY KEY,
                    name VARCHAR(200) NOT NULL,
                    description VARCHAR(2000),
                    price_cents INTEGER NOT NULL CHECK (price_cents >= 0),
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                )
                """
            )
        connection.commit()


@app.get("/healthz", include_in_schema=False)
def healthz() -> dict[str, str]:
    with get_connection() as connection:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
            cursor.fetchone()
    return {"status": "ok"}


@app.get("/products/{product_id}", response_model=Product)
def get_product(product_id: int) -> Product:
    with get_connection() as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT id, name, description, price_cents
                FROM products
                WHERE id = %s
                """,
                (product_id,),
            )
            row = cursor.fetchone()

    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Product not found",
        )

    return Product(
        id=row[0],
        name=row[1],
        description=row[2],
        price_cents=row[3],
    )


@app.post(
    "/products",
    response_model=Product,
    status_code=status.HTTP_201_CREATED,
)
def create_product(product: ProductCreate) -> Product:
    with get_connection() as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO products (name, description, price_cents)
                VALUES (%s, %s, %s)
                RETURNING id, name, description, price_cents
                """,
                (product.name, product.description, product.price_cents),
            )
            row = cursor.fetchone()
        connection.commit()

    return Product(
        id=row[0],
        name=row[1],
        description=row[2],
        price_cents=row[3],
    )
