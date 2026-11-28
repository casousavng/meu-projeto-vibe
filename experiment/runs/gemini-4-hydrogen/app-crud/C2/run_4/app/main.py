from contextlib import asynccontextmanager
from typing import Annotated

from fastapi import FastAPI, HTTPException, Path, Request, status
from psycopg import Error as PsycopgError

from app.config import DatabaseConfig
from app.db import create_pool, init_schema
from app.schemas import ProductCreate, ProductResponse

INSERT_PRODUCT_SQL = """
INSERT INTO products (name, description, price)
VALUES (%s, %s, %s)
RETURNING id, name, description, price, created_at;
"""

SELECT_PRODUCT_BY_ID_SQL = """
SELECT id, name, description, price, created_at
FROM products
WHERE id = %s;
"""

HEALTHCHECK_SQL = "SELECT 1;"


@asynccontextmanager
async def lifespan(app: FastAPI):
    db_config = DatabaseConfig.from_env()
    pool = create_pool(db_config)
    await pool.open()
    await init_schema(pool)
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


@app.get("/healthz", status_code=status.HTTP_200_OK)
async def healthcheck(request: Request) -> dict[str, str]:
    pool = request.app.state.db_pool
    try:
        async with pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(HEALTHCHECK_SQL)
                await cur.fetchone()
    except PsycopgError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database unavailable",
        ) from exc
    return {"status": "ok"}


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
    async with pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                INSERT_PRODUCT_SQL,
                (payload.name, payload.description, payload.price),
            )
            row = await cur.fetchone()
        await conn.commit()

    if row is None:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to create product",
        )
    return ProductResponse.model_validate(row)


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
    async with pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute(SELECT_PRODUCT_BY_ID_SQL, (product_id,))
            row = await cur.fetchone()

    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Product not found",
        )
    return ProductResponse.model_validate(row)
