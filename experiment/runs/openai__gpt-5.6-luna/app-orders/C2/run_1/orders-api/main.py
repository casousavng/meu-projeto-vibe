import os
from contextlib import contextmanager
from typing import Generator

import httpx
import psycopg
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field


app = FastAPI(title="orders-api")

DB_CONFIG = {
    "host": os.environ["DB_HOST"],
    "port": int(os.getenv("DB_PORT", "5432")),
    "dbname": os.environ["DB_NAME"],
    "user": os.environ["DB_USER"],
    "password": os.environ["DB_PASSWORD"],
}

INVENTORY_API_URL = os.environ["INVENTORY_API_URL"].rstrip("/")


class OrderRequest(BaseModel):
    product_id: str = Field(min_length=1, max_length=100)
    quantity: int = Field(gt=0, le=10000)


class OrderResponse(BaseModel):
    id: int
    product_id: str
    quantity: int
    status: str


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
                CREATE TABLE IF NOT EXISTS orders (
                    id BIGSERIAL PRIMARY KEY,
                    product_id TEXT NOT NULL,
                    quantity INTEGER NOT NULL CHECK (quantity > 0),
                    status TEXT NOT NULL CHECK (status IN ('confirmed', 'rejected'))
                )
                """
            )
        connection.commit()


@app.on_event("startup")
def startup() -> None:
    initialize_database()


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/orders", response_model=OrderResponse, status_code=201)
async def create_order(request: OrderRequest) -> OrderResponse:
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            inventory_response = await client.post(
                f"{INVENTORY_API_URL}/reserve",
                json={
                    "product_id": request.product_id,
                    "quantity": request.quantity,
                },
            )
    except httpx.HTTPError as exc:
        raise HTTPException(
            status_code=503,
            detail="Inventory service unavailable",
        ) from exc

    if inventory_response.status_code != 200:
        with db_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    INSERT INTO orders (product_id, quantity, status)
                    VALUES (%s, %s, %s)
                    RETURNING id, product_id, quantity, status
                    """,
                    (request.product_id, request.quantity, "rejected"),
                )
                row = cursor.fetchone()
            connection.commit()

        return OrderResponse(
            id=row[0],
            product_id=row[1],
            quantity=row[2],
            status=row[3],
        )

    with db_connection() as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO orders (product_id, quantity, status)
                VALUES (%s, %s, %s)
                RETURNING id, product_id, quantity, status
                """,
                (request.product_id, request.quantity, "confirmed"),
            )
            row = cursor.fetchone()
        connection.commit()

    return OrderResponse(
        id=row[0],
        product_id=row[1],
        quantity=row[2],
        status=row[3],
    )
