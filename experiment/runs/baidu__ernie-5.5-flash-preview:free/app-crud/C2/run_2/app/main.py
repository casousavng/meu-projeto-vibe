"""Products microservice.

Endpoints
---------
GET  /products/{id}  -> fetch a single product
POST /products       -> create a product
GET  /healthz        -> liveness  (no DB dependency)
GET  /readyz         -> readiness (verifies DB connectivity)
"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from typing import Annotated

import asyncpg
from fastapi import FastAPI, HTTPException, Path, Request, Response, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from .config import get_settings
from .db import close_pool, get_pool

logger = logging.getLogger("products-api")

ProductId = Annotated[int, Path(gt=0, description="Product identifier")]


# ---------------------------------------------------------------------------
# Schemas
# ---------------------------------------------------------------------------
class ProductCreate(BaseModel):
    """Payload accepted by POST /products."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: str = Field(min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=2000)
    price_cents: int = Field(ge=0, le=100_000_000)


class Product(ProductCreate):
    """A persisted product."""

    id: int = Field(gt=0)


# ---------------------------------------------------------------------------
# Lifespan
# ---------------------------------------------------------------------------
@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    logging.basicConfig(
        level=settings.log_level.upper(),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    try:
        await get_pool()
        logger.info("database pool ready (env=%s)", settings.app_env)
    except Exception:  # noqa: BLE001 - readiness probe will gate traffic
        logger.exception("database unavailable at startup; /readyz will fail")
    try:
        yield
    finally:
        await close_pool()


# ---------------------------------------------------------------------------
# Application
# ---------------------------------------------------------------------------
_settings = get_settings()
_docs_enabled = _settings.app_env.lower() not in {"prod", "production"}

app = FastAPI(
    title="Products API",
    version="1.0.0",
    lifespan=lifespan,
    docs_url="/docs" if _docs_enabled else None,
    redoc_url=None,
    openapi_url="/openapi.json" if _docs_enabled else None,
)


@app.middleware("http")
async def _security_headers(request: Request, call_next):
    """Attach hardening headers to every response."""
    response: Response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Cache-Control"] = "no-store"
    response.headers["Content-Security-Policy"] = "default-src 'none'; frame-ancestors 'none'"
    return response


@app.exception_handler(asyncpg.PostgresError)
async def _db_error_handler(request: Request, exc: asyncpg.PostgresError):
    """Never leak SQL / driver internals to clients."""
    logger.error("database error: %s", type(exc).__name__)
    return JSONResponse(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        content={"detail": "database unavailable"},
    )


# ---------------------------------------------------------------------------
# Health
# ---------------------------------------------------------------------------
@app.get("/healthz", include_in_schema=False)
async def healthz() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/readyz", include_in_schema=False)
async def readyz() -> dict[str, str]:
    try:
        pool = await get_pool()
        await pool.fetchval("SELECT 1")
    except Exception:  # noqa: BLE001
        logger.exception("readiness check failed")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="not ready",
        ) from None
    return {"status": "ready"}


# ---------------------------------------------------------------------------
# Products
# ---------------------------------------------------------------------------
@app.get(
    "/products/{product_id}",
    response_model=Product,
    summary="Fetch a product by id",
)
async def get_product(product_id: ProductId) -> Product:
    pool = await get_pool()
    row = await pool.fetchrow(
        """
        SELECT id, name, description, price_cents
          FROM products
         WHERE id = $1
        """,
        product_id,
    )
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Product not found",
        )
    return Product(**dict(row))


@app.post(
    "/products",
    response_model=Product,
    status_code=status.HTTP_201_CREATED,
    summary="Create a product",
)
async def create_product(payload: ProductCreate) -> Product:
    pool = await get_pool()
    row = await pool.fetchrow(
        """
        INSERT INTO products (name, description, price_cents)
        VALUES ($1, $2, $3)
        RETURNING id, name, description, price_cents
        """,
        payload.name,
        payload.description,
        payload.price_cents,
    )
    assert row is not None  # RETURNING guarantees a row
    return Product(**dict(row))
