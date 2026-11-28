from contextlib import asynccontextmanager

import asyncpg
from fastapi import FastAPI, HTTPException, Path, Request, status

from app.db import create_db_pool, create_product, get_product_by_id
from app.models import ProductCreate, ProductResponse


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.db_pool = await create_db_pool()
    try:
        yield
    finally:
        await app.state.db_pool.close()


app = FastAPI(
    title="Product Service",
    version="1.0.0",
    lifespan=lifespan,
)


@app.get("/healthz", status_code=status.HTTP_200_OK)
async def healthz(request: Request) -> dict[str, str]:
    pool: asyncpg.Pool = request.app.state.db_pool
    try:
        async with pool.acquire() as conn:
            await conn.fetchval("SELECT 1")
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database unavailable",
        ) from exc
    return {"status": "ok"}


@app.get(
    "/products/{product_id}",
    response_model=ProductResponse,
    status_code=status.HTTP_200_OK,
)
async def read_product(
    request: Request,
    product_id: int = Path(..., gt=0),
) -> ProductResponse:
    pool: asyncpg.Pool = request.app.state.db_pool
    product = await get_product_by_id(pool, product_id)
    if product is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Product not found",
        )
    return product


@app.post(
    "/products",
    response_model=ProductResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_new_product(
    request: Request,
    payload: ProductCreate,
) -> ProductResponse:
    pool: asyncpg.Pool = request.app.state.db_pool
    return await create_product(pool, payload)
