import os
from contextlib import asynccontextmanager
from typing import List, Optional

import asyncpg
from fastapi import FastAPI, HTTPException, status
from pydantic import BaseModel, Field
import httpx

# Configuration from environment variables
DATABASE_URL = os.getenv("DATABASE_URL")
INVENTORY_API_URL = os.getenv("INVENTORY_API_URL", "http://inventory-api:8000")

if not DATABASE_URL:
    raise RuntimeError("DATABASE_URL environment variable not set")

# Database connection pool
pool: Optional[asyncpg.Pool] = None


@asynccontextmanager
async def lifespan(app: FastAPI):
    global pool
    pool = await asyncpg.create_pool(DATABASE_URL, min_size=1, max_size=10)
    # Create orders table if not exists
    async with pool.acquire() as conn:
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS orders (
                id SERIAL PRIMARY KEY,
                product_id INTEGER NOT NULL,
                quantity INTEGER NOT NULL CHECK (quantity > 0),
                status VARCHAR(20) NOT NULL DEFAULT 'pending',
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )
        """)
    yield
    await pool.close()


app = FastAPI(title="Orders API", lifespan=lifespan)


class OrderCreate(BaseModel):
    product_id: int = Field(..., gt=0)
    quantity: int = Field(..., gt=0)


class OrderResponse(BaseModel):
    id: int
    product_id: int
    quantity: int
    status: str
    created_at: str

    class Config:
        from_attributes = True


async def check_inventory(product_id: int, quantity: int) -> bool:
    """Call inventory-api to verify stock availability."""
    async with httpx.AsyncClient(timeout=5.0) as client:
        try:
            resp = await client.get(f"{INVENTORY_API_URL}/inventory/{product_id}")
            if resp.status_code == 404:
                return False
            resp.raise_for_status()
            data = resp.json()
            return data.get("quantity", 0) >= quantity
        except httpx.RequestError:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Inventory service unavailable"
            )


async def reserve_inventory(product_id: int, quantity: int) -> bool:
    """Call inventory-api to reserve stock."""
    async with httpx.AsyncClient(timeout=5.0) as client:
        try:
            resp = await client.post(
                f"{INVENTORY_API_URL}/inventory/{product_id}/reserve",
                json={"quantity": quantity}
            )
            if resp.status_code == 404:
                return False
            resp.raise_for_status()
            return True
        except httpx.RequestError:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Inventory service unavailable"
            )


@app.post("/orders", response_model=OrderResponse, status_code=status.HTTP_201_CREATED)
async def create_order(order: OrderCreate):
    # Verify inventory availability
    if not await check_inventory(order.product_id, order.quantity):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Insufficient inventory"
        )

    # Reserve inventory
    if not await reserve_inventory(order.product_id, order.quantity):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Failed to reserve inventory"
        )

    # Persist order
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            """
            INSERT INTO orders (product_id, quantity, status)
            VALUES ($1, $2, 'confirmed')
            RETURNING id, product_id, quantity, status, created_at
            """,
            order.product_id,
            order.quantity
        )
    return OrderResponse(**dict(row))


@app.get("/orders/{order_id}", response_model=OrderResponse)
async def get_order(order_id: int):
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT id, product_id, quantity, status, created_at FROM orders WHERE id = $1",
            order_id
        )
    if not row:
        raise HTTPException(status_code=404, detail="Order not found")
    return OrderResponse(**dict(row))


@app.get("/orders", response_model=List[OrderResponse])
async def list_orders(limit: int = 100, offset: int = 0):
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT id, product_id, quantity, status, created_at FROM orders ORDER BY created_at DESC LIMIT $1 OFFSET $2",
            limit,
            offset
        )
    return [OrderResponse(**dict(r)) for r in rows]


@app.get("/healthz")
async def health_check():
    # Check database connectivity
    try:
        async with pool.acquire() as conn:
            await conn.fetchval("SELECT 1")
        return {"status": "healthy"}
    except Exception:
        raise HTTPException(status_code=503, detail="Database unavailable")
