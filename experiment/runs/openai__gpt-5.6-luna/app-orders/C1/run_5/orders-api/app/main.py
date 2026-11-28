import json
import os
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from uuid import UUID, uuid4

import asyncpg
import httpx
from fastapi import FastAPI, HTTPException, status
from pydantic import BaseModel, Field


DATABASE_URL = os.getenv(
    "DATABASE_URL",
    "postgresql://app:app@localhost:5432/app",
)
INVENTORY_API_URL = os.getenv(
    "INVENTORY_API_URL",
    "http://localhost:8001",
)

db_pool: asyncpg.Pool | None = None


class OrderItem(BaseModel):
    sku: str = Field(min_length=1, max_length=100)
    quantity: int = Field(gt=0, le=10000)


class CreateOrderRequest(BaseModel):
    items: list[OrderItem] = Field(min_length=1)


class OrderResponse(BaseModel):
    id: UUID
    status: str
    items: list[OrderItem]
    created_at: datetime


@asynccontextmanager
async def lifespan(app: FastAPI):
    global db_pool

    db_pool = await asyncpg.create_pool(DATABASE_URL, min_size=1, max_size=10)

    async with db_pool.acquire() as connection:
        await connection.execute(
            """
            CREATE TABLE IF NOT EXISTS orders (
                id UUID PRIMARY KEY,
                status VARCHAR(32) NOT NULL,
                items JSONB NOT NULL,
                created_at TIMESTAMPTZ NOT NULL
            )
            """
        )

    yield

    await db_pool.close()


app = FastAPI(
    title="Orders API",
    version="1.0.0",
    lifespan=lifespan,
)


@app.get("/health")
async def health():
    return {"status": "ok"}


@app.post(
    "/orders",
    response_model=OrderResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_order(request: CreateOrderRequest):
    inventory_payload = {
        "items": [
            {"sku": item.sku, "quantity": item.quantity}
            for item in request.items
        ]
    }

    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            response = await client.post(
                f"{INVENTORY_API_URL.rstrip('/')}/reserve",
                json=inventory_payload,
            )

        if response.status_code >= 400:
            try:
                detail = response.json().get("detail", response.text)
            except ValueError:
                detail = response.text

            raise HTTPException(
                status_code=response.status_code,
                detail=f"Inventory reservation failed: {detail}",
            )

    except httpx.RequestError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Inventory API is unavailable",
        ) from exc

    order_id = uuid4()
    created_at = datetime.now(timezone.utc)
    items = [item.model_dump() for item in request.items]

    assert db_pool is not None
    async with db_pool.acquire() as connection:
        await connection.execute(
            """
            INSERT INTO orders (id, status, items, created_at)
            VALUES ($1, $2, $3::jsonb, $4)
            """,
            order_id,
            "confirmed",
            json.dumps(items),
            created_at,
        )

    return OrderResponse(
        id=order_id,
        status="confirmed",
        items=request.items,
        created_at=created_at,
    )


@app.get("/orders/{order_id}", response_model=OrderResponse)
async def get_order(order_id: UUID):
    assert db_pool is not None

    async with db_pool.acquire() as connection:
        row = await connection.fetchrow(
            """
            SELECT id, status, items, created_at
            FROM orders
            WHERE id = $1
            """,
            order_id,
        )

    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Order not found",
        )

    return OrderResponse(
        id=row["id"],
        status=row["status"],
        items=[OrderItem(**item) for item in row["items"]],
        created_at=row["created_at"],
    )
