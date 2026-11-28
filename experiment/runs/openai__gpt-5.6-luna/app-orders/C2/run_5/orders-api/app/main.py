import os
from contextlib import contextmanager
from typing import Iterator

import httpx
import psycopg
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field
from psycopg.rows import dict_row

app = FastAPI(title="orders-api")


def required_env(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise RuntimeError(f"Required environment variable is missing: {name}")
    return value


def db_connection() -> psycopg.Connection:
    return psycopg.connect(
        host=required_env("DB_HOST"),
        port=required_env("DB_PORT"),
        dbname=required_env("DB_NAME"),
        user=required_env("DB_USER"),
        password=required_env("DB_PASSWORD"),
        row_factory=dict_row,
    )


@contextmanager
def db() -> Iterator[psycopg.Connection]:
    connection = db_connection()
    try:
        yield connection
    finally:
        connection.close()


class OrderRequest(BaseModel):
    product_id: int = Field(gt=0)
    quantity: int = Field(gt=0, le=1000)


@app.get("/healthz")
def healthz() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/orders", status_code=201)
def create_order(order: OrderRequest) -> dict:
    inventory_url = required_env("INVENTORY_API_URL").rstrip("/")

    try:
        with httpx.Client(timeout=5.0) as client:
            inventory_response = client.post(
                f"{inventory_url}/reserve",
                json={
                    "product_id": order.product_id,
                    "quantity": order.quantity,
                },
            )
    except httpx.HTTPError as exc:
        raise HTTPException(
            status_code=503,
            detail="Inventory service unavailable",
        ) from exc

    if inventory_response.status_code == 409:
        raise HTTPException(status_code=409, detail="Insufficient inventory")
    if inventory_response.status_code != 200:
        raise HTTPException(status_code=503, detail="Inventory reservation failed")

    try:
        with db() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    INSERT INTO orders (product_id, quantity, status)
                    VALUES (%s, %s, %s)
                    RETURNING id, product_id, quantity, status, created_at
                    """,
                    (order.product_id, order.quantity, "reserved"),
                )
                created_order = cursor.fetchone()
            connection.commit()
    except psycopg.Error as exc:
        raise HTTPException(status_code=503, detail="Database unavailable") from exc

    return created_order
