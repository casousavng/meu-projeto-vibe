import logging
from typing import Annotated

from fastapi import FastAPI, HTTPException, Path, Request, status
from psycopg import Error as PsycopgError

from app.db import lifespan_pool
from app.schemas import ProductCreate, ProductResponse

logger = logging.getLogger("products_service")

app = FastAPI(
    title="Products Service",
    version="1.0.0",
    lifespan=lifespan_pool,
)


@app.get("/healthz", status_code=status.HTTP_200_OK)
async def healthz() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/readyz", status_code=status.HTTP_200_OK)
async def readyz(request: Request) -> dict[str, str]:
    pool = request.app.state.db_pool
    try:
        async with pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute("SELECT 1")
                await cur.fetchone()
    except PsycopgError as exc:
        logger.error("Readiness check failed: %s", type(exc).__name__)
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
    request: Request,
) -> ProductResponse:
    pool = request.app.state.db_pool
    query = """
        INSERT INTO products (name, description, price)
        VALUES (%s, %s, %s)
        RETURNING id, name, description, price, created_at;
    """
    try:
        async with pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    query,
                    (payload.name, payload.description, payload.price),
                )
                row = await cur.fetchone()
            await conn.commit()
    except PsycopgError as exc:
        logger.error("Failed to create product: %s", type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Internal database error",
        ) from exc

    return ProductResponse(**row)


@app.get(
    "/products/{product_id}",
    response_model=ProductResponse,
    status_code=status.HTTP_200_OK,
)
async def get_product(
    product_id: Annotated[int, Path(ge=1)],
    request: Request,
) -> ProductResponse:
    pool = request.app.state.db_pool
    query = """
        SELECT id, name, description, price, created_at
        FROM products
        WHERE id = %s;
    """
    try:
        async with pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(query, (product_id,))
                row = await cur.fetchone()
    except PsycopgError as exc:
        logger.error("Failed to fetch product: %s", type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Internal database error",
        ) from exc

    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Product not found",
        )

    return ProductResponse(**row)
