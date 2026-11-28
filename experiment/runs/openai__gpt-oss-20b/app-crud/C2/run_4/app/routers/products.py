from fastapi import APIRouter, HTTPException, Depends
from pydantic import BaseModel, Field
from typing import Optional
import asyncpg
import os

router = APIRouter()

# Pydantic models
class ProductCreate(BaseModel):
    name: str = Field(..., max_length=100)
    description: Optional[str] = Field(None, max_length=500)
    price: float = Field(..., gt=0)

class ProductOut(ProductCreate):
    id: int

# Dependency to get a connection pool
async def get_pool() -> asyncpg.Pool:
    return await asyncpg.create_pool(
        host=os.getenv("DB_HOST"),
        port=int(os.getenv("DB_PORT", 5432)),
        user=os.getenv("DB_USER"),
        password=os.getenv("DB_PASSWORD"),
        database=os.getenv("DB_NAME"),
        min_size=1,
        max_size=10,
    )

# GET /products/{id}
@router.get("/{id}", response_model=ProductOut)
async def get_product(id: int, pool: asyncpg.Pool = Depends(get_pool)):
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT id, name, description, price FROM products WHERE id = $1", id
        )
        if not row:
            raise HTTPException(status_code=404, detail="Product not found")
        return ProductOut(**row)

# POST /products
@router.post("/", response_model=ProductOut, status_code=201)
async def create_product(product: ProductCreate, pool: asyncpg.Pool = Depends(get_pool)):
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            """
            INSERT INTO products (name, description, price)
            VALUES ($1, $2, $3)
            RETURNING id, name, description, price
            """,
            product.name,
            product.description,
            product.price,
        )
        return ProductOut(**row)
