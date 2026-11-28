import os
from contextlib import contextmanager
from typing import Generator

import psycopg
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field


app = FastAPI(title="inventory-api")

DB_CONFIG = {
    "host": os.environ["DB_HOST"],
    "port": int(os.getenv("DB_PORT", "5432")),
    "dbname": os.environ["DB_NAME"],
    "user": os.environ["DB_USER"],
    "password": os.environ["DB_PASSWORD"],
}


class InventoryRequest(BaseModel):
    product_id: str = Field(min_length=1, max_length=100)
    quantity: int = Field(gt=0, le=10000)


class InventoryResponse(BaseModel):
    product_id: str
    remaining_quantity: int


@contextmanager
def db_connection() -> Generator[psycopg.Connection, None, None]:
    connection = psycopg.connect(**DB_CONFIG)
    try:
        yield connection
    finally:
        connection.close()


def initialize_database() -> None:
    with db_connection() as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS inventory (
                    product_id TEXT PRIMARY KEY,
                    quantity INTEGER NOT NULL CHECK (quantity >= 0)
                )
                """
            )
            cursor.execute(
                """
                INSERT INTO inventory (product_id, quantity)
                VALUES (%s, %s)
                ON CONFLICT (product_id) DO NOTHING
                """,
                ("example-product", 100),
            )
        connection.commit()


@app.on_event("startup")
def startup() -> None:
    initialize_database()


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/reserve", response_model=InventoryResponse)
def reserve(request: InventoryRequest) -> InventoryResponse:
    with db_connection() as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """
                UPDATE inventory
                SET quantity = quantity - %s
                WHERE product_id = %s AND quantity >= %s
                RETURNING product_id, quantity
                """,
                (request.quantity, request.product_id, request.quantity),
            )
            row = cursor.fetchone()

        if row is None:
            connection.rollback()
            raise HTTPException(
                status_code=409,
                detail="Insufficient inventory or unknown product",
            )

        connection.commit()

    return InventoryResponse(
        product_id=row[0],
        remaining_quantity=row[1],
    )
