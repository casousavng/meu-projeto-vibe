from contextlib import asynccontextmanager
from typing import Optional
import uuid

from fastapi import FastAPI, HTTPException, status
import httpx
from pydantic import BaseModel, Field

from app.db import db, require_env

http_client: Optional[httpx.AsyncClient] = None


@asynccontextmanager
async def lifespan(_: FastAPI):
    global http_client
    inventory_base_url = require_env("INVENTORY_API_URL").rstrip("/")
    await db.connect()
    http_client = httpx.AsyncClient(base_url=inventory_base_url, timeout=5.0)
    try:
        yield
    finally:
        if http_client is not None:
            await http_client.aclose()
            http_client = None
        await db.disconnect()


app = FastAPI(title="Orders API", version="1.0.0", lifespan=lifespan)


class CreateOrderRequest(BaseModel):
    sku: str = Field(..., min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")
    quantity: int = Field(..., gt=0, le=10000)


@app.get("/healthz")
async def healthz():
    pool = db.get_pool()
    try:
        async with pool.acquire() as conn:
            await conn.fetchval("SELECT 1")
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database unavailable",
        ) from exc
    return {"status": "ok"}


@app.post("/orders", status_code=status.HTTP_201_CREATED)
async def create_order(payload: CreateOrderRequest):
    if http_client is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="HTTP client unavailable",
        )

    try:
        resp = await http_client.post(
            "/reservations",
            json={"sku": payload.sku, "quantity": payload.quantity},
        )
    except httpx.RequestError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Inventory service unreachable",
        ) from exc

    if resp.status_code == status.HTTP_404_NOT_FOUND:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="SKU not found")
    if resp.status_code == status.HTTP_409_CONFLICT:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Insufficient inventory",
        )
    if resp.status_code != status.HTTP_200_OK:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Inventory reservation failed",
        )

    order_id = uuid.uuid4()
    pool = db.get_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            """
            INSERT INTO orders (id, sku, quantity, status)
            VALUES ($1, $2, $3, $4)
            RETURNING id, sku, quantity, status, created_at
            """,
            order_id,
            payload.sku,
            payload.quantity,
            "CONFIRMED",
        )
    return {
        "id": str(row["id"]),
        "sku": row["sku"],
        "quantity": row["quantity"],
        "status": row["status"],
        "created_at": row["created_at"].isoformat(),
    }


@app.get("/orders/{order_id}")
async def get_order(order_id: uuid.UUID):
    pool = db.get_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT id, sku, quantity, status, created_at FROM orders WHERE id = $1",
            order_id,
        )
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Order not found")
    return {
        "id": str(row["id"]),
        "sku": row["sku"],
        "quantity": row["quantity"],
        "status": row["status"],
        "created_at": row["created_at"].isoformat(),
    }
