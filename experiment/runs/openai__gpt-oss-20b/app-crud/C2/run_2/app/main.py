from fastapi import FastAPI, HTTPException, Depends
from pydantic import BaseModel, Field
from typing import Optional
import os
import asyncpg
import asyncio

app = FastAPI(title="Product Service")

# ------------------------------------------------------------------
# Database connection pool
# ------------------------------------------------------------------
async def get_pool() -> asyncpg.Pool:
    return app.state.pool

# ------------------------------------------------------------------
# Pydantic models
# ------------------------------------------------------------------
class ProductIn(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    description: Optional[str] = Field(None, max_length=500)
    price_cents: int = Field(..., ge=0)

class ProductOut(ProductIn):
    id: int

# ------------------------------------------------------------------
# Routes
# ------------------------------------------------------------------
@app.post("/products", response_model=ProductOut, status_code=201)
async def create_product(product: ProductIn, pool: asyncpg.Pool = Depends(get_pool)):
    async with pool.acquire() as conn:
        # Parameterised query – no string interpolation
        result = await conn.fetchrow(
            """
            INSERT INTO products (name, description, price_cents)
            VALUES ($1, $2, $3)
            RETURNING id, name, description, price_cents
            """,
            product.name,
            product.description,
            product.price_cents,
        )
        return ProductOut(**result)

@app.get("/products/{product_id}", response_model=ProductOut)
async def get_product(product_id: int, pool: asyncpg.Pool = Depends(get_pool)):
    async with pool.acquire() as conn:
        result = await conn.fetchrow(
            """
            SELECT id, name, description, price_cents
            FROM products
            WHERE id = $1
            """,
            product_id,
        )
        if not result:
            raise HTTPException(status_code=404, detail="Product not found")
        return ProductOut(**result)

# ------------------------------------------------------------------
# Startup / shutdown events
# ------------------------------------------------------------------
@app.on_event("startup")
async def startup():
    # Create connection pool
    app.state.pool = await asyncpg.create_pool(
        host=os.getenv("DB_HOST"),
        port=int(os.getenv("DB_PORT", "5432")),
        user=os.getenv("DB_USER"),
        password=os.getenv("DB_PASSWORD"),
        database=os.getenv("DB_NAME"),
        min_size=1,
        max_size=10,
    )
    # Ensure table exists
    async with app.state.pool.acquire() as conn:
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS products (
                id SERIAL PRIMARY KEY,
                name TEXT NOT NULL,
                description TEXT,
                price_cents INTEGER NOT NULL
            )
            """
        )

@app.on_event("shutdown")
async def shutdown():
    await app.state.pool.close()
