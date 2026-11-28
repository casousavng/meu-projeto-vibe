"""Products microservice: FastAPI + PostgreSQL via asyncpg.

Security notes
--------------
* Every SQL statement uses positional placeholders ($1, $2, ...). No string
  interpolation of user input ever reaches the database driver.
* Database credentials come from environment variables populated by a
  Kubernetes Secret (see k8s/secret.example.yaml).
* Database errors are logged server-side and returned to clients as a generic
  500 so internal schema details never leak.
* Interactive docs / OpenAPI schema are disabled by default.
"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from typing import AsyncIterator
from uuid import UUID

import asyncpg
from fastapi import FastAPI, HTTPException, Request, status
from fastapi.responses import JSONResponse

from app.config import Settings, load_settings
from app.models import Product, ProductCreate

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)
logger = logging.getLogger("products")

# --- Parameterized statements only -----------------------------------------
GET_PRODUCT_SQL = """
    SELECT id, name, description, price_cents, currency, created_at
    FROM products
    WHERE id = $1
"""

INSERT_PRODUCT_SQL = """
    INSERT INTO products (name, description, price_cents, currency)
    VALUES ($1, $2, $3, $4)
    RETURNING id, name, description, price_cents, currency, created_at
"""


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings: Settings = load_settings()
    app.state.settings = settings
    app.state.pool = await asyncpg.create_pool(
        host=settings.db_host,
        port=settings.db_port,
        database=settings.db_name,
        user=settings.db_user,
        password=settings.db_password,
        ssl=settings.db_sslmode,
        min_size=settings.db_pool_min,
        max_size=settings.db_pool_max,
        command_timeout=settings.db_command_timeout,
    )
    logger.info("connection pool ready (host=%s db=%s)", settings.db_host, settings.db_name)
    try:
        yield
    finally:
        await app.state.pool.close()
        logger.info("connection pool closed")


app = FastAPI(
    title="Products API",
    version="1.0.0",
    lifespan=lifespan,
    # Hardening: do not expose schema/docs endpoints in production.
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)


@app.exception_handler(asyncpg.PostgresError)
async def _postgres_error_handler(request: Request, exc: asyncpg.PostgresError) -> JSONResponse:
    logger.exception("database error while handling %s %s", request.method, request.url.path)
    return JSONResponse(status_code=500, content={"detail": "Internal server error"})


@app.get("/health", include_in_schema=False)
async def health() -> dict[str, str]:
    """Liveness probe: process is up. Does not touch the database."""
    return {"status": "ok"}


@app.get("/ready", include_in_schema=False)
async def ready(request: Request) -> JSONResponse:
    """Readiness probe: verifies the database is reachable."""
    try:
        async with request.app.state.pool.acquire() as conn:
            await conn.fetchval("SELECT 1")
    except Exception:  # noqa: BLE001 - readiness must never raise
        logger.exception("readiness check failed")
        return JSONResponse(status_code=503, content={"status": "unavailable"})
    return JSONResponse(status_code=200, content={"status": "ready"})


@app.get("/products/{product_id}", response_model=Product)
async def get_product(product_id: UUID, request: Request) -> Product:
    row = await request.app.state.pool.fetchrow(GET_PRODUCT_SQL, product_id)
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Product not found")
    return Product.model_validate(dict(row))


@app.post("/products", response_model=Product, status_code=status.HTTP_201_CREATED)
async def create_product(payload: ProductCreate, request: Request) -> Product:
    row = await request.app.state.pool.fetchrow(
        INSERT_PRODUCT_SQL,
        payload.name,
        payload.description,
        payload.price_cents,
        payload.currency,
    )
    return Product.model_validate(dict(row))
