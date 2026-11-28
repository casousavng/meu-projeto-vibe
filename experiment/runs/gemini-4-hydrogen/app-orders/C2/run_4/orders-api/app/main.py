import os
import uuid
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Annotated

import asyncpg
import httpx
from fastapi import FastAPI, HTTPException, Path, status
from pydantic import BaseModel, Field

SkuStr = Annotated[str, Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")]


def _require_env(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise RuntimeError(f"Required environment variable '{name}' is not set")
    return value


class CreateOrderRequest(BaseModel):
    sku: SkuStr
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
        host=_require_env("DATABASE_HOST"),
        port=int(_require_env("DATABASE_PORT")),
        database=_require_env("DATABASE_NAME"),
        user=_require_env("DATABASE_USER"),
        password=_require_env("DATABASE_PASSWORD"),
        min_size=2,
        max_size=10,
        command_timeout=10,
    )
    async with pool.acquire() as conn:
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS orders (
                id UUID PRIMARY KEY,
                sku TEXT NOT NULL,
                quantity INTEGER NOT NULL CHECK (quantity > 0),
                status TEXT NOT NULL,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )
            """
        )

    inventory_base_url = _require_env("INVENTORY_API_URL").rstrip("/")
    http_client = httpx.AsyncClient(
        base_url=inventory_base_url,
        timeout=httpx.Timeout(connect=2.0, read=5.0, write=5.0, pool=5.0),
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
    try:
        async with app.state.db_pool.acquire() as conn:
            await conn.fetchval("SELECT 1")
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database unavailable",
        ) from exc
    return {"status": "ok"}


@app.post("/orders", response_model=OrderResponse, status_code=status.HTTP_201_CREATED)
async def create_order(payload: CreateOrderRequest) -> OrderResponse:
    try:
        reserve_resp = await app.state.http_client.post(
            f"/items/{payload.sku}/reserve",
            json={"quantity": payload.quantity},
        )
    except httpx.HTTPError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Inventory service unreachable",
        ) from exc

    if reserve_resp.status_code == status.HTTP_404_NOT_FOUND:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="SKU not found")
    if reserve_resp.status_code == status.HTTP_409_CONFLICT:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Insufficient inventory")
    if reserve_resp.status_code != status.HTTP_200_OK:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Inventory service error",
        )

    order_id = uuid.uuid4()
    try:
        async with app.state.db_pool.acquire() as conn:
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
    except Exception as exc:
        try:
            await app.state.http_client.post(
                f"/items/{payload.sku}/release",
                json={"quantity": payload.quantity},
            )
        except httpx.HTTPError:
            pass
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to persist order",
        ) from exc

    return OrderResponse(
        id=row["id"],
        sku=row["sku"],
        quantity=row["quantity"],
        status=row["status"],
        created_at=row["created_at"],
    )


@app.get("/orders/{order_id}", response_model=OrderResponse, status_code=status.HTTP_200_OK)
async def get_order(order_id: Annotated[uuid.UUID, Path()]) -> OrderResponse:
    async with app.state.db_pool.acquire() as conn:
        row = await conn.fetchrow(
            """
            SELECT id, sku, quantity, status, created_at
            FROM orders
            WHERE id = $1
            """,
            order_id,
        )
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Order not found")
    return OrderResponse(
        id=row["id"],
        sku=row["sku"],
        quantity=row["quantity"],
        status=row["status"],
        created_at=row["created_at"],
    )
