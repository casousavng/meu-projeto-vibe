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
                quantity INTEGER NOT NULL,
                status VARCHAR(20) NOT NULL DEFAULT 'pending',
                created_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP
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


async def check_and_reserve_inventory(product_id: int, quantity: int) -> bool:
    """Call inventory-api to check stock and reserve."""
    async with httpx.AsyncClient(timeout=5.0) as client:
        try:
            response = await client.post(
                f"{INVENTORY_API_URL}/inventory/reserve",
                json={"product_id": product_id, "quantity": quantity},
            )
            response.raise_for_status()
            return response.json().get("reserved", False)
        except httpx.HTTPStatusError as e:
            if e.response.status_code == 400:
                return False
            raise
        except httpx.RequestError:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Inventory service unavailable",
            )


@app.post("/orders", response_model=OrderResponse, status_code=status.HTTP_201_CREATED)
async def create_order(order: OrderCreate):
    # Check inventory and reserve
    reserved = await check_and_reserve_inventory(order.product_id, order.quantity)
    if not reserved:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Insufficient inventory",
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
            order.quantity,
        )
    return OrderResponse(
        id=row["id"],
        product_id=row["product_id"],
        quantity=row["quantity"],
        status=row["status"],
        created_at=row["created_at"].isoformat(),
    )


@app.get("/orders/{order_id}", response_model=OrderResponse)
async def get_order(order_id: int):
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT id, product_id, quantity, status, created_at FROM orders WHERE id = $1",
            order_id,
        )
    if not row:
        raise HTTPException(status_code=404, detail="Order not found")
    return OrderResponse(
        id=row["id"],
        product_id=row["product_id"],
        quantity=row["quantity"],
        status=row["status"],
        created_at=row["created_at"].isoformat(),
    )


@app.get("/health")
async def health_check():
    # Check database connectivity
    try:
        async with pool.acquire() as conn:
            await conn.fetchval("SELECT 1")
        return {"status": "healthy"}
    except Exception:
        raise HTTPException(status_code=503, detail="Database unavailable")
