from contextlib import asynccontextmanager
from typing import Annotated

import asyncpg
from fastapi import Depends, FastAPI, HTTPException, Path, Request, status

from app.config import Settings
from app.db import create_db_pool
from app.schemas import ProductCreate, ProductResponse


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = Settings.from_env()
    pool = await create_db_pool(settings)
    app.state.db_pool = pool
    try:
        yield
    finally:
        await pool.close()


app = FastAPI(
    title="Product Service",
    version="1.0.0",
    lifespan=lifespan,
)


def get_db_pool(request: Request) -> asyncpg.Pool:
    return request.app.state.db_pool


@app.get("/health", status_code=status.HTTP_200_OK)
async def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/ready", status_code=status.HTTP_200_OK)
async def readiness(pool: Annotated[asyncpg.Pool, Depends(get_db_pool)]) -> dict[str, str]:
    try:
        async with pool.acquire() as conn:
            await conn.fetchval("SELECT 1")
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database unavailable",
        ) from exc
    return {"status": "ready"}


@app.post(
    "/products",
    response_model=ProductResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_product(
    payload: ProductCreate,
    pool: Annotated[asyncpg.Pool, Depends(get_db_pool)],
) -> ProductResponse:
    query = """
        INSERT INTO products (name, description, price, stock)
        VALUES ($1, $2, $3, $4)
        RETURNING id, name, description, price, stock, created_at
    """
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            query,
            payload.name,
            payload.description,
            payload.price,
            payload.stock,
        )
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to create product",
        )
    return ProductResponse(**dict(row))


@app.get(
    "/products/{product_id}",
    response_model=ProductResponse,
    status_code=status.HTTP_200_OK,
)
async def get_product(
    product_id: Annotated[int, Path(gt=0)],
    pool: Annotated[asyncpg.Pool, Depends(get_db_pool)],
) -> ProductResponse:
    query = """
        SELECT id, name, description, price, stock, created_at
        FROM products
        WHERE id = $1
    """
    async with pool.acquire() as conn:
        row = await conn.fetchrow(query, product_id)
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Product not found",
        )
    return ProductResponse(**dict(row))
