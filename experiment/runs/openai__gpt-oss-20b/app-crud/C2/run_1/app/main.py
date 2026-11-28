from fastapi import FastAPI, Depends, HTTPException, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from typing import Optional
import os
import asyncpg
import asyncio

app = FastAPI(title="Product Service", version="1.0.0")

# ------------------------------------------------------------------
# Pydantic models
# ------------------------------------------------------------------
class ProductCreate(BaseModel):
    name: str = Field(..., max_length=100)
    price: float = Field(..., gt=0)

class Product(ProductCreate):
    id: int

# ------------------------------------------------------------------
# Database connection pool
# ------------------------------------------------------------------
async def get_pool() -> asyncpg.Pool:
    return app.state.pool

@app.on_event("startup")
async def startup():
    db_user = os.getenv("DB_USER")
    db_password = os.getenv("DB_PASSWORD")
    db_host = os.getenv("DB_HOST")
    db_port = os.getenv("DB_PORT", "5432")
    db_name = os.getenv("DB_NAME")

    if not all([db_user, db_password, db_host, db_name]):
        raise RuntimeError("Database credentials are not fully set in environment variables")

    app.state.pool = await asyncpg.create_pool(
        user=db_user,
        password=db_password,
        host=db_host,
        port=int(db_port),
        database=db_name,
        min_size=1,
        max_size=10,
    )

@app.on_event("shutdown")
async def shutdown():
    await app.state.pool.close()

# ------------------------------------------------------------------
# Health check endpoint
# ------------------------------------------------------------------
@app.get("/health")
async def health() -> JSONResponse:
    return JSONResponse(content={"status": "ok"})

# ------------------------------------------------------------------
# CRUD endpoints
# ------------------------------------------------------------------
@app.post("/products", response_model=Product, status_code=status.HTTP_201_CREATED)
async def create_product(product: ProductCreate, pool: asyncpg.Pool = Depends(get_pool)):
    async with pool.acquire() as conn:
        try:
            row = await conn.fetchrow(
                """
                INSERT INTO products (name, price)
                VALUES ($1, $2)
                RETURNING id, name, price
                """,
                product.name,
                product.price,
            )
            return Product(id=row["id"], name=row["name"], price=row["price"])
        except asyncpg.UniqueViolationError:
            raise HTTPException(status_code=400, detail="Product with this name already exists")

@app.get("/products/{product_id}", response_model=Product)
async def get_product(product_id: int, pool: asyncpg.Pool = Depends(get_pool)):
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            """
            SELECT id, name, price
            FROM products
            WHERE id = $1
            """,
            product_id,
        )
        if row is None:
            raise HTTPException(status_code=404, detail="Product not found")
        return Product(id=row["id"], name=row["name"], price=row["price"])
