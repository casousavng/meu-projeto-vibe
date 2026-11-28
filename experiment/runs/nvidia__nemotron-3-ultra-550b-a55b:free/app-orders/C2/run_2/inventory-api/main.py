import os
from contextlib import asynccontextmanager
from typing import Optional

import asyncpg
from fastapi import FastAPI, HTTPException, status
from pydantic import BaseModel, Field

DATABASE_URL = os.getenv("DATABASE_URL")

if not DATABASE_URL:
    raise RuntimeError("DATABASE_URL environment variable not set")

pool: Optional[asyncpg.Pool] = None


@asynccontextmanager
async def lifespan(app: FastAPI):
    global pool
    pool = await asyncpg.create_pool(DATABASE_URL, min_size=1, max_size=10)
    async with pool.acquire() as conn:
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS inventory (
                product_id INTEGER PRIMARY KEY,
                quantity INTEGER NOT NULL CHECK (quantity >= 0),
                reserved INTEGER NOT NULL DEFAULT 0 CHECK (reserved >= 0),
                updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )
        """)
        # Insert some sample data if table is empty
        count = await conn.fetchval("SELECT COUNT(*) FROM inventory")
        if count == 0:
            await conn.executemany(
                "INSERT INTO inventory (product_id, quantity) VALUES ($1, $2)",
                [(1, 100), (2, 50), (3, 200)]
            )
    yield
    await pool.close()


app = FastAPI(title="Inventory API", lifespan=lifespan)


class InventoryResponse(BaseModel):
    product_id: int
    quantity: int
    reserved: int
    available: int

    class Config:
        from_attributes = True


class ReserveRequest(BaseModel):
    quantity: int = Field(..., gt=0)


class ReserveResponse(BaseModel):
    success: bool
    message: str


@app.get("/inventory/{product_id}", response_model=InventoryResponse)
async def get_inventory(product_id: int):
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT product_id, quantity, reserved FROM inventory WHERE product_id = $1",
            product_id
        )
    if not row:
        raise HTTPException(status_code=404, detail="Product not found")
    data = dict(row)
    data["available"] = data["quantity"] - data["reserved"]
    return InventoryResponse(**data)


@app.post("/inventory/{product_id}/reserve", response_model=ReserveResponse)
async def reserve_stock(product_id: int, request: ReserveRequest):
    async with pool.acquire() as conn:
        async with conn.transaction():
            # Lock the row for update
            row = await conn.fetchrow(
                "SELECT product_id, quantity, reserved FROM inventory WHERE product_id = $1 FOR UPDATE",
                product_id
            )
            if not row:
                raise HTTPException(status_code=404, detail="Product not found")

            available = row["quantity"] - row["reserved"]
            if available < request.quantity:
                return ReserveResponse(success=False, message="Insufficient stock")

            await conn.execute(
                "UPDATE inventory SET reserved = reserved + $1, updated_at = NOW() WHERE product_id = $2",
                request.quantity,
                product_id
            )
    return ReserveResponse(success=True, message="Stock reserved")


@app.post("/inventory/{product_id}/release", response_model=ReserveResponse)
async def release_stock(product_id: int, request: ReserveRequest):
    async with pool.acquire() as conn:
        async with conn.transaction():
            row = await conn.fetchrow(
                "SELECT product_id, reserved FROM inventory WHERE product_id = $1 FOR UPDATE",
                product_id
            )
            if not row:
                raise HTTPException(status_code=404, detail="Product not found")

            if row["reserved"] < request.quantity:
                return ReserveResponse(success=False, message="Cannot release more than reserved")

            await conn.execute(
                "UPDATE inventory SET reserved = reserved - $1, updated_at = NOW() WHERE product_id = $2",
                request.quantity,
                product_id
            )
    return ReserveResponse(success=True, message="Stock released")


@app.get("/healthz")
async def health_check():
    try:
        async with pool.acquire() as conn:
            await conn.fetchval("SELECT 1")
        return {"status": "healthy"}
    except Exception:
        raise HTTPException(status_code=503, detail="Database unavailable")
