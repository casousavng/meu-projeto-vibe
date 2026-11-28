import os
from contextlib import asynccontextmanager

import httpx
import psycopg
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

DATABASE_URL = os.environ["DATABASE_URL"]
INVENTORY_API_URL = os.environ["INVENTORY_API_URL"]


def init_db() -> None:
    with psycopg.connect(DATABASE_URL) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS orders (
                id BIGSERIAL PRIMARY KEY,
                sku TEXT NOT NULL,
                quantity INTEGER NOT NULL CHECK (quantity > 0),
                created_at TIMESTAMPTZ NOT NULL DEFAULT now()
            )
            """
        )


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    yield


app = FastAPI(title="orders-api", lifespan=lifespan)


class OrderRequest(BaseModel):
    sku: str = Field(min_length=1, max_length=200)
    quantity: int = Field(gt=0, le=10000)


@app.get("/healthz")
def healthz():
    return {"status": "ok"}


@app.post("/orders", status_code=201)
async def create_order(order: OrderRequest):
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            response = await client.post(
                f"{INVENTORY_API_URL}/reserve",
                json={"sku": order.sku, "quantity": order.quantity},
            )
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=503, detail="Inventory service unavailable") from exc

    if response.status_code == 409:
        raise HTTPException(status_code=409, detail="Insufficient inventory")
    if response.status_code != 200:
        raise HTTPException(status_code=503, detail="Inventory reservation failed")

    try:
        with psycopg.connect(DATABASE_URL) as conn:
            row = conn.execute(
                """
                INSERT INTO orders (sku, quantity)
                VALUES (%s, %s)
                RETURNING id, sku, quantity, created_at
                """,
                (order.sku, order.quantity),
            ).fetchone()
    except psycopg.Error as exc:
        raise HTTPException(status_code=500, detail="Order persistence failed") from exc

    return {
        "id": row[0],
        "sku": row[1],
        "quantity": row[2],
        "created_at": row[3],
    }
