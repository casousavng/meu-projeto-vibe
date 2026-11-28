from fastapi import FastAPI, HTTPException, Depends
from pydantic import BaseModel, Field
from typing import Optional

from .db import get_pool
import asyncpg

app = FastAPI(title="Product Service", version="1.0.0")


class ProductCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=200)
    price: float = Field(..., gt=0)


class Product(ProductCreate):
    id: int


async def fetch_product(pool: asyncpg.Pool, product_id: int) -> Optional[Product]:
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT id, name, price FROM products WHERE id = $1", product_id
        )
        if row:
            return Product(id=row["id"], name=row["name"], price=row["price"])
        return None


async def create_product(pool: asyncpg.Pool, product: ProductCreate) -> Product:
    async with pool.acquire() as conn:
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


@app.get("/health")
async def health():
    return {"status": "ok"}


@app.get("/products/{product_id}", response_model=Product)
async def get_product(product_id: int, pool=Depends(get_pool)):
    product = await fetch_product(pool, product_id)
    if not product:
        raise HTTPException(status_code=404, detail="Product not found")
    return product


@app.post("/products", response_model=Product, status_code=201)
async def post_product(product: ProductCreate, pool=Depends(get_pool)):
    created = await create_product(pool, product)
    return created
```

---
