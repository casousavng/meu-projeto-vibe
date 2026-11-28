import os
from typing import Optional

import asyncpg
from fastapi import FastAPI, HTTPException, status
from pydantic import BaseModel, Field

app = FastAPI(title="Product Service")


# ---------- Pydantic models ----------
class ProductBase(BaseModel):
    name: str = Field(..., max_length=100)
    description: Optional[str] = Field(None, max_length=500)
    price: float = Field(..., gt=0)


class ProductCreate(ProductBase):
    pass


class Product(ProductBase):
    id: int


# ---------- Database connection ----------
@app.on_event("startup")
async def startup():
    """Create a connection pool on startup."""
    app.state.db_pool = await asyncpg.create_pool(
        host=os.getenv("DB_HOST", "postgres"),
        port=int(os.getenv("DB_PORT", "5432")),
        database=os.getenv("DB_NAME", "products"),
        user=os.getenv("DB_USER"),
        password=os.getenv("DB_PASSWORD"),
        min_size=1,
        max_size=5,
    )
    # Ensure the table exists (idempotent)
    async with app.state.db_pool.acquire() as conn:
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS products (
                id SERIAL PRIMARY KEY,
                name TEXT NOT NULL,
                description TEXT,
                price NUMERIC NOT NULL
            );
            """
        )


@app.on_event("shutdown")
async def shutdown():
    """Close the connection pool on shutdown."""
    await app.state.db_pool.close()


# ---------- Health endpoint ----------
@app.get("/health", tags=["Health"])
async def health():
    return {"status": "ok"}


# ---------- CRUD endpoints ----------
@app.get("/products/{product_id}", response_model=Product, tags=["Products"])
async def get_product(product_id: int):
    async with app.state.db_pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT id, name, description, price FROM products WHERE id = $1;",
            product_id,
        )
        if row is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Product with id {product_id} not found",
            )
        return Product(**row)


@app.post(
    "/products",
    response_model=Product,
    status_code=status.HTTP_201_CREATED,
    tags=["Products"],
)
async def create_product(product: ProductCreate):
    async with app.state.db_pool.acquire() as conn:
        row = await conn.fetchrow(
            """
            INSERT INTO products (name, description, price)
            VALUES ($1, $2, $3)
            RETURNING id, name, description, price;
            """,
            product.name,
            product.description,
            product.price,
        )
        return Product(**row)
```

---
