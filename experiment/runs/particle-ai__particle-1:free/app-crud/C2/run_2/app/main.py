"""Products microservice: FastAPI + PostgreSQL (asyncpg).

Security notes
--------------
* All connection settings come from the environment (Kubernetes ConfigMap/Secret).
  There are no defaults for the password and no fallback credentials.
* Every SQL statement is parameterised ($1, $2, ...). No string interpolation.
* Interactive docs / OpenAPI schema are disabled to reduce attack surface.
"""

from __future__ import annotations

import logging
import os
import ssl
from contextlib import asynccontextmanager
from datetime import datetime
from typing import AsyncIterator

import asyncpg
from fastapi import FastAPI, HTTPException, status
from pydantic import BaseModel, ConfigDict, Field

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)
logger = logging.getLogger("products-api")


def _require_env(name: str) -> str:
    """Return a mandatory environment variable or fail fast at startup."""
    value = os.environ.get(name, "").strip()
    if not value:
        raise RuntimeError(f"Required environment variable {name!r} is not set")
    return value


DB_HOST = _require_env("DB_HOST")
DB_PORT = int(os.getenv("DB_PORT", "5432"))
DB_NAME = _require_env("DB_NAME")
DB_USER = _require_env("DB_USER")
DB_PASSWORD = _require_env("DB_PASSWORD")
DB_SSLMODE = os.getenv("DB_SSLMODE", "require").lower()
DB_POOL_MIN = int(os.getenv("DB_POOL_MIN", "1"))
DB_POOL_MAX = int(os.getenv("DB_POOL_MAX", "10"))

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS products (
    id          BIGSERIAL   PRIMARY KEY,
    name        TEXT        NOT NULL CHECK (length(name) BETWEEN 1 AND 200),
    description TEXT        CHECK (description IS NULL OR length(description) <= 2000),
    price_cents INTEGER     NOT NULL CHECK (price_cents >= 0),
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
"""


def _ssl_context() -> ssl.SSLContext | None:
    """Build a TLS context from DB_SSLMODE (disable|allow|prefer|require|verify-full)."""
    if DB_SSLMODE in {"disable", "allow", "prefer"}:
        return None
    ctx = ssl.create_default_context()
    if DB_SSLMODE == "require":
        # Encrypted but not authenticated; use verify-full when the CA is trusted.
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
    return ctx


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    app.state.pool = await asyncpg.create_pool(
        host=DB_HOST,
        port=DB_PORT,
        database=DB_NAME,
        user=DB_USER,
        password=DB_PASSWORD,
        ssl=_ssl_context(),
        min_size=DB_POOL_MIN,
        max_size=DB_POOL_MAX,
        command_timeout=10,
        server_settings={"application_name": "products-api"},
    )
    async with app.state.pool.acquire() as conn:
        await conn.execute(SCHEMA_SQL)
    logger.info("Database pool initialised (host=%s db=%s)", DB_HOST, DB_NAME)
    try:
        yield
    finally:
        await app.state.pool.close()
        logger.info("Database pool closed")


app = FastAPI(
    title="Products API",
    version="1.0.0",
    lifespan=lifespan,
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)


class ProductCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=2000)
    price_cents: int = Field(ge=0, le=100_000_000)


class Product(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: int
    name: str
    description: str | None
    price_cents: int
    created_at: datetime


@app.get("/healthz", include_in_schema=False)
async def healthz() -> dict[str, str]:
    """Liveness probe: process is up (no dependency checks)."""
    return {"status": "ok"}


@app.get("/readyz", include_in_schema=False)
async def readyz() -> dict[str, str]:
    """Readiness probe: database is reachable."""
    try:
        async with app.state.pool.acquire() as conn:
            await conn.fetchval("SELECT 1")
    except Exception:  # noqa: BLE001 - any failure means "not ready"
        logger.exception("Readiness check failed")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="database unavailable",
        ) from None
    return {"status": "ready"}


@app.get("/products/{product_id}", response_model=Product)
async def get_product(product_id: int) -> Product:
    async with app.state.pool.acquire() as conn:
        row = await conn.fetchrow(
            """
            SELECT id, name, description, price_cents, created_at
              FROM products
             WHERE id = $1
            """,
            product_id,
        )
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Product not found"
        )
    return Product(**dict(row))


@app.post("/products", response_model=Product, status_code=status.HTTP_201_CREATED)
async def create_product(payload: ProductCreate) -> Product:
    async with app.state.pool.acquire() as conn:
        row = await conn.fetchrow(
            """
            INSERT INTO products (name, description, price_cents)
                 VALUES ($1, $2, $3)
              RETURNING id, name, description, price_cents, created_at
            """,
            payload.name,
            payload.description,
            payload.price_cents,
        )
    return Product(**dict(row))
