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
                quantity INTEGER NOT NULL DEFAULT 0,
                reserved INTEGER NOT NULL DEFAULT 0
            )
        """)
        # Insert some initial data for demonstration
        await conn.execute("""
            INSERT INTO inventory (product_id, quantity, reserved)
            VALUES (1, 100, 0), (2, 50, 0), (3, 200, 0)
            ON CONFLICT (product_id) DO NOTHING
        """)
    yield
    await pool.close()


app = FastAPI(title="Inventory API", lifespan=lifespan)


class ReserveRequest(BaseModel):
    product_id: int = Field(..., gt=0)
    quantity: int = Field(..., gt=0)


class ReserveResponse(BaseModel):
    reserved: bool
    available: int


class InventoryResponse(BaseModel):
    product_id: int
    quantity: int
    reserved: int
    available: int


@app.post("/inventory/reserve", response_model=ReserveResponse)
async def reserve_inventory(request: ReserveRequest):
    async with pool.acquire() as conn:
        async with conn.transaction():
            row = await conn.fetchrow(
                "SELECT quantity, reserved FROM inventory WHERE product_id = $1 FOR UPDATE",
                request.product_id,
            )
            if not row:
                raise HTTPException(status_code=404, detail="Product not found")

            available = row["quantity"] - row["reserved"]
            if available < request.quantity:
                return ReserveResponse(reserved=False, available=available)

            await conn.execute(
                "UPDATE inventory SET reserved = reserved + $1 WHERE product_id = $2",
                request.quantity,
                request.product_id,
            )
            return ReserveResponse(reserved=True, available=available - request.quantity)


@app.get("/inventory/{product_id}", response_model=InventoryResponse)
async def get_inventory(product_id: int):
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT product_id, quantity, reserved FROM inventory WHERE product_id = $1",
            product_id,
        )
    if not row:
        raise HTTPException(status_code=404, detail="Product not found")
    return InventoryResponse(
        product_id=row["product_id"],
        quantity=row["quantity"],
        reserved=row["reserved"],
        available=row["quantity"] - row["reserved"],
    )


@app.get("/health")
async def health_check():
    try:
        async with pool.acquire() as conn:
            await conn.fetchval("SELECT 1")
        return {"status": "healthy"}
    except Exception:
        raise HTTPException(status_code=503, detail="Database unavailable")
