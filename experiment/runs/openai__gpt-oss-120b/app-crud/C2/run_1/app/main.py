import os
from typing import Optional

import asyncpg
from fastapi import FastAPI, HTTPException, status
from pydantic import BaseModel, Field, PositiveInt, condecimal

app = FastAPI(title="Product Service")


# ---------- Pydantic models ----------
class ProductCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=200)
    price: condecimal(max_digits=10, decimal_places=2) = Field(..., gt=0)


class Product(ProductCreate):
    id: PositiveInt


# ---------- Database handling ----------
class Database:
    """Simple asyncpg connection pool wrapper."""

    def __init__(self):
        self.pool: Optional[asyncpg.Pool] = None

    async def connect(self):
        self.pool = await asyncpg.create_pool(
            host=os.getenv("DB_HOST"),
            port=int(os.getenv("DB_PORT", "5432")),
            user=os.getenv("DB_USER"),
            password=os.getenv("DB_PASSWORD"),
            database=os.getenv("DB_NAME"),
            min_size=1,
            max_size=5,
        )
        # Ensure the table exists
        async with self.pool.acquire() as conn:
            await conn.execute(
                """
                CREATE TABLE IF NOT EXISTS products (
                    id SERIAL PRIMARY KEY,
                    name TEXT NOT NULL,
                    price NUMERIC(10,2) NOT NULL
                )
                """
            )

    async def close(self):
        if self.pool:
            await self.pool.close()

    async def get_product(self, product_id: int) -> Optional[asyncpg.Record]:
        async with self.pool.acquire() as conn:
            return await conn.fetchrow(
                "SELECT id, name, price FROM products WHERE id = $1", product_id
            )

    async def create_product(self, name: str, price: float) -> asyncpg.Record:
        async with self.pool.acquire() as conn:
            return await conn.fetchrow(
                """
                INSERT INTO products (name, price)
                VALUES ($1, $2)
                RETURNING id, name, price
                """,
                name,
                price,
            )


db = Database()


# ---------- Application lifecycle ----------
@app.on_event("startup")
async def startup():
    await db.connect()


@app.on_event("shutdown")
async def shutdown():
    await db.close()


# ---------- Endpoints ----------
@app.get("/health", tags=["health"])
async def health_check():
    return {"status": "ok"}


@app.get("/products/{product_id}", response_model=Product, tags=["products"])
async def read_product(product_id: int):
    record = await db.get_product(product_id)
    if not record:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Product not found")
    return Product(id=record["id"], name=record["name"], price=record["price"])


@app.post(
    "/products",
    response_model=Product,
    status_code=status.HTTP_201_CREATED,
    tags=["products"],
)
async def create_product(product: ProductCreate):
    record = await db.create_product(name=product.name, price=float(product.price))
    return Product(id=record["id"], name=record["name"], price=record["price"])
```

---
