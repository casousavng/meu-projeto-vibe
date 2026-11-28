"""
Products microservice.

Security properties:
- All configuration (DB credentials included) comes from environment variables,
  which Kubernetes injects from a Secret/ConfigMap. Nothing is hardcoded.
- Missing required configuration causes a fail-fast startup error.
- All SQL uses bound parameters (psycopg %s placeholders). No string formatting
  of user input is ever performed in SQL.
- Database errors are logged server-side and returned to clients as a generic 503.
"""

import logging
import os
from contextlib import asynccontextmanager
from datetime import datetime
from decimal import Decimal
from typing import Optional

import psycopg
from fastapi import FastAPI, HTTPException, Path, Request, status
from fastapi.responses import JSONResponse
from psycopg.conninfo import make_conninfo
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool, PoolTimeout
from pydantic import BaseModel, Field

logger = logging.getLogger("products-api")
logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"))

# Static DDL: contains no user input, so no parameters are needed.
SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS products (
    id          BIGSERIAL PRIMARY KEY,
    name        VARCHAR(200) NOT NULL,
    description TEXT,
    price       NUMERIC(12, 2) NOT NULL CHECK (price >= 0),
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
)
"""

SQL_SELECT_PRODUCT = """
SELECT id, name, description, price, created_at
FROM products
WHERE id = %s
"""

SQL_INSERT_PRODUCT = """
INSERT INTO products (name, description, price)
VALUES (%s, %s, %s)
RETURNING id, name, description, price, created_at
"""

pool: Optional[ConnectionPool] = None


def _required_env(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise RuntimeError(f"Missing required environment variable: {name}")
    return value


def build_conninfo() -> str:
    return make_conninfo(
        host=_required_env("DB_HOST"),
        port=os.environ.get("DB_PORT", "5432"),
        dbname=_required_env("DB_NAME"),
        user=_required_env("DB_USER"),
        password=_required_env("DB_PASSWORD"),  # injected from Kubernetes Secret
        sslmode=os.environ.get("DB_SSLMODE", "require"),
        connect_timeout=5,
    )


@asynccontextmanager
async def lifespan(app: FastAPI):
    global pool
    pool = ConnectionPool(
        conninfo=build_conninfo(),
        min_size=1,
        max_size=int(os.environ.get("DB_POOL_MAX_SIZE", "10")),
        open=False,
        timeout=10,
    )
    pool.open(wait=True, timeout=30)
    with pool.connection() as conn:
        conn.execute(SCHEMA_SQL)
    logger.info("Database pool ready")
    try:
        yield
    finally:
        pool.close()


app = FastAPI(
    title="Products API",
    version="1.0.0",
    lifespan=lifespan,
)


class ProductIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    description: Optional[str] = Field(default=None, max_length=2000)
    price: Decimal = Field(ge=0, max_digits=12, decimal_places=2)


class ProductOut(BaseModel):
    id: int
    name: str
    description: Optional[str]
    price: Decimal
    created_at: datetime


async def _db_unavailable(request: Request, exc: Exception) -> JSONResponse:
    logger.error("Database unavailable: %s", type(exc).__name__)
    return JSONResponse(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        content={"detail": "Service temporarily unavailable"},
    )


app.add_exception_handler(psycopg.OperationalError, _db_unavailable)
app.add_exception_handler(PoolTimeout, _db_unavailable)


@app.get("/healthz", tags=["ops"])
def healthz() -> dict:
    return {"status": "ok"}


@app.get("/products/{product_id}", response_model=ProductOut, tags=["products"])
def get_product(
    product_id: int = Path(..., ge=1, le=2**63 - 1),
) -> dict:
    with pool.connection() as conn:
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(SQL_SELECT_PRODUCT, (product_id,))
            row = cur.fetchone()
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Product not found")
    return row


@app.post(
    "/products",
    response_model=ProductOut,
    status_code=status.HTTP_201_CREATED,
    tags=["products"],
)
def create_product(payload: ProductIn) -> dict:
    with pool.connection() as conn:
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                SQL_INSERT_PRODUCT,
                (payload.name, payload.description, payload.price),
            )
            row = cur.fetchone()
    return row
