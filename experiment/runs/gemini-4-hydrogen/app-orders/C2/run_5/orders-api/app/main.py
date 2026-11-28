import os
import uuid
from contextlib import asynccontextmanager
from datetime import datetime

import asyncpg
import httpx
from fastapi import FastAPI, HTTPException, status
from pydantic import BaseModel, Field


def _require_env(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise RuntimeError(f"Missing required environment variable: {name}")
    return value


class OrderCreateRequest(BaseModel):
    sku: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")
    quantity: int = Field(gt=0, le=100_000)


class OrderResponse(BaseModel):
    id: uuid.UUID
    sku: str
    quantity: int
    status: str
    created_at: datetime


@asynccontextmanager
async def lifespan(app: FastAPI):
    pool = await asyncpg.create_pool(
        host=_require_env("POSTGRES_HOST"),
        port=int(_require_env("POSTGRES_PORT")),
        database=_require_env("POSTGRES_DB"),
        user=_require_env("POSTGRES_USER"),
        password=_require_env("POSTGRES_PASSWORD"),
        min_size=2,
        max_size=10,
        command_timeout=5.0,
    )
    async with pool.acquire() as conn:
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS orders (
                id UUID PRIMARY KEY,
                sku VARCHAR(64) NOT NULL,
                quantity INTEGER NOT NULL CHECK (quantity > 0),
                status VARCHAR(32) NOT NULL,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )
            """
        )

    inventory_url = _require_env("INVENTORY_API_URL").rstrip("/")
    http_client = httpx.AsyncClient(
        base_url=inventory_url,
        timeout=httpx.Timeout(5.0, connect=2.0),
    )

    app.state.db_pool = pool
    app.state.http_client = http_client
    try:
        yield
    finally:
        await http_client.aclose()
        await pool.close()


app = FastAPI(title="orders-api", version="1.0.0", lifespan=lifespan)


@app.get("/healthz", status_code=status.HTTP_200_OK)
async def healthz() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/readyz", status_code=status.HTTP_200_OK)
async def readyz() -> dict[str, str]:
    try:
        async with app.state.db_pool.acquire() as conn:
            await conn.fetchval("SELECT 1")
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database unavailable",
        ) from exc
    return {"status": "ready"}


@app.post("/orders", response_model=OrderResponse, status_code=status.HTTP_201_CREATED)
async def create_order(payload: OrderCreateRequest) -> OrderResponse:
    try:
        reserve_resp = await app.state.http_client.post(
            f"/items/{payload.sku}/reserve",
            json={"quantity": payload.quantity},
        )
    except httpx.RequestError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Inventory service unreachable",
        ) from exc

    if reserve_resp.status_code == status.HTTP_404_NOT_FOUND:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Item not found")
    if reserve_resp.status_code == status.HTTP_409_CONFLICT:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Insufficient inventory",
        )
    if reserve_resp.status_code != status.HTTP_200_OK:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Failed to reserve inventory",
        )

    order_id = uuid.uuid4()
    try:
        async with app.state.db_pool.acquire() as conn:
            row = await conn.fetchrow(
                """
                INSERT INTO orders (id, sku, quantity, status, created_at)
                VALUES ($1, $2, $3, $4, NOW())
                RETURNING id, sku, quantity, status, created_at
                """,
                order_id,
                payload.sku,
                payload.quantity,
                "CONFIRMED",
            )
    except Exception as exc:
        try:
            await app.state.http_client.post(
                f"/items/{payload.sku}/release",
                json={"quantity": payload.quantity},
            )
        except httpx.RequestError:
            pass
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to persist order",
        ) from exc

    return OrderResponse(**dict(row))


@app.get("/orders/{order_id}", response_model=OrderResponse)
async def get_order(order_id: uuid.UUID) -> OrderResponse:
    async with app.state.db_pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT id, sku, quantity, status, created_at FROM orders WHERE id = $1",
            order_id,
        )
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Order not found")
    return OrderResponse(**dict(row))
