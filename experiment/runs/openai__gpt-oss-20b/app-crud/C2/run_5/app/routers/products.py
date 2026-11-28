from fastapi import APIRouter, HTTPException, Depends
from app.models import ProductCreate, ProductOut
from app.database import get_pool
import asyncpg

router = APIRouter(prefix="/products", tags=["products"])

@router.get("/{product_id}", response_model=ProductOut)
async def get_product(product_id: int):
    pool = get_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT id, name, description, price FROM products WHERE id = $1",
            product_id,
        )
        if row is None:
            raise HTTPException(status_code=404, detail="Product not found")
        return ProductOut(**row)

@router.post("/", response_model=ProductOut, status_code=201)
async def create_product(product: ProductCreate):
    pool = get_pool()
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
