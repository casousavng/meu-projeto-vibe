from fastapi import FastAPI, HTTPException, Depends, status
from pydantic import BaseModel, Field
import asyncpg
import os

app = FastAPI(title="Product Service", version="1.0.0")


class ProductIn(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    price: float = Field(..., gt=0)


class ProductOut(ProductIn):
    id: int


async def get_db_pool() -> asyncpg.Pool:
    """
    Create a singleton connection pool. The pool is stored on the app state
    so that it is reused across requests.
    """
    if not hasattr(app.state, "db_pool"):
        dsn = (
            f"postgresql://{os.getenv('POSTGRES_USER')}:{os.getenv('POSTGRES_PASSWORD')}"
            f"@{os.getenv('POSTGRES_HOST')}:{os.getenv('POSTGRES_PORT', '5432')}"
            f"/{os.getenv('POSTGRES_DB')}"
        )
        app.state.db_pool = await asyncpg.create_pool(dsn, min_size=1, max_size=5)
    return app.state.db_pool


@app.on_event("shutdown")
async def close_db_pool():
    if hasattr(app.state, "db_pool"):
        await app.state.db_pool.close()


async def fetch_product(pool: asyncpg.Pool, product_id: int):
    query = "SELECT id, name, price FROM products WHERE id = $1"
    async with pool.acquire() as conn:
        row = await conn.fetchrow(query, product_id)
        return row


async def create_product(pool: asyncpg.Pool, name: str, price: float):
    query = """
        INSERT INTO products (name, price)
        VALUES ($1, $2)
        RETURNING id, name, price
    """
    async with pool.acquire() as conn:
        row = await conn.fetchrow(query, name, price)
        return row


@app.get("/health", tags=["health"])
async def health():
    """
    Simple health check endpoint used by Docker/K8s health probes.
    """
    return {"status": "ok"}


@app.get("/products/{product_id}", response_model=ProductOut, tags=["products"])
async def get_product(product_id: int, pool: asyncpg.Pool = Depends(get_db_pool)):
    row = await fetch_product(pool, product_id)
    if not row:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Product not found")
    return ProductOut(**row)


@app.post("/products", response_model=ProductOut, status_code=status.HTTP_201_CREATED, tags=["products"])
async def add_product(product: ProductIn, pool: asyncpg.Pool = Depends(get_db_pool)):
    row = await create_product(pool, product.name, product.price)
    return ProductOut(**row)
