import os
from decimal import Decimal
from typing import Any

import psycopg
from fastapi import FastAPI, HTTPException, status
from pydantic import BaseModel, Field
from psycopg.rows import dict_row


def required_env(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise RuntimeError(f"Required environment variable is missing: {name}")
    return value


def database_connection() -> psycopg.Connection[Any]:
    return psycopg.connect(
        host=required_env("DB_HOST"),
        port=int(required_env("DB_PORT")),
        dbname=required_env("DB_NAME"),
        user=required_env("DB_USER"),
        password=required_env("DB_PASSWORD"),
        row_factory=dict_row,
        connect_timeout=5,
    )


class ProductCreate(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    description: str | None = Field(default=None, max_length=2000)
    price: Decimal = Field(gt=0, max_digits=12, decimal_places=2)


class Product(ProductCreate):
    id: int


app = FastAPI(title="Products API", version="1.0.0")


@app.get("/healthz", include_in_schema=False)
def healthz() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/products/{product_id}", response_model=Product)
def get_product(product_id: int) -> Product:
    query = """
        SELECT id, name, description, price
        FROM products
        WHERE id = %s
    """

    try:
        with database_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(query, (product_id,))
                row = cursor.fetchone()
    except psycopg.Error as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database unavailable",
        ) from exc

    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Product not found",
        )

    return Product(**row)


@app.post(
    "/products",
    response_model=Product,
    status_code=status.HTTP_201_CREATED,
)
def create_product(product: ProductCreate) -> Product:
    query = """
        INSERT INTO products (name, description, price)
        VALUES (%s, %s, %s)
        RETURNING id, name, description, price
    """

    try:
        with database_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    query,
                    (product.name, product.description, product.price),
                )
                row = cursor.fetchone()
    except psycopg.Error as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database unavailable",
        ) from exc

    if row is None:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Product could not be created",
        )

    return Product(**row)
