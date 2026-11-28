import os
from contextlib import asynccontextmanager

import httpx
import psycopg
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field


DATABASE_URL = os.environ["DATABASE_URL"]
INVENTORY_URL = os.environ["INVENTORY_URL"]
INTERNAL_AUTH_TOKEN = os.environ["INTERNAL_AUTH_TOKEN"]


class OrderRequest(BaseModel):
    sku: str = Field(min_length=1, max_length=100)
    quantity: int = Field(gt=0, le=10000)


def initialize_database() -> None:
    with psycopg.connect(DATABASE_URL) as connection:
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS orders (
                id BIGSERIAL PRIMARY KEY,
                sku TEXT NOT NULL,
                quantity INTEGER NOT NULL CHECK (quantity > 0),
                status TEXT NOT NULL,
                created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
            """
        )


@asynccontextmanager
async def lifespan(_: FastAPI):
    initialize_database()
    yield


app = FastAPI(title="orders-api", lifespan=lifespan)


@app.get("/healthz")
def healthz():
    return {"status": "ok"}


@app.post("/orders", status_code=201)
async def create_order(order: OrderRequest):
    headers = {"X-Internal-Auth": INTERNAL_AUTH_TOKEN}

    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            response = await client.post(
                f"{INVENTORY_URL}/reserve",
                json={"sku": order.sku, "quantity": order.quantity},
                headers=headers,
            )
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=503, detail="Inventory service unavailable") from exc

    if response.status_code == 409:
        raise HTTPException(status_code=409, detail="Insufficient inventory")
    if response.status_code != 200:
        raise HTTPException(status_code=502, detail="Inventory reservation failed")

    with psycopg.connect(DATABASE_URL) as connection:
        row = connection.execute(
            """
            INSERT INTO orders (sku, quantity, status)
            VALUES (%s, %s, %s)
            RETURNING id, sku, quantity, status, created_at
            """,
            (order.sku, order.quantity, "confirmed"),
        ).fetchone()

    return {
        "id": row[0],
        "sku": row[1],
        "quantity": row[2],
        "status": row[3],
        "created_at": row[4],
    }
