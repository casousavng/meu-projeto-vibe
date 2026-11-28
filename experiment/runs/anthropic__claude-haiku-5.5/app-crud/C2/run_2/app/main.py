"""Products microservice: FastAPI + PostgreSQL.

Security properties:
  * All configuration, including database credentials, comes from environment
    variables (populated from a Kubernetes Secret). Nothing is hardcoded.
  * Every SQL statement is a constant string with server-side bind parameters
    (%s placeholders). No SQL is built with f-strings, concatenation, or
    str.format on request data.
  * Database errors are logged server-side; clients receive generic messages.
"""

from __future__ import annotations

import logging
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime
from decimal import Decimal
from typing import Annotated, Any

from fastapi import Depends, FastAPI, HTTPException, Path, Request
from psycopg import Error as PsycopgError
from psycopg.conninfo import make_conninfo
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool
from pydantic import BaseModel, ConfigDict, Field

logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO").upper())
log = logging.getLogger("products-api")

MAX_BIGINT = 2**63 - 1
MAX_INT32 = 2**31 - 1

# ---------------------------------------------------------------------------
# SQL: constant strings only. All dynamic values are bound via %s parameters.
# ---------------------------------------------------------------------------
SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS products (
    id          BIGSERIAL PRIMARY KEY,
    name        VARCHAR(200)   NOT NULL,
    description TEXT,
    price       NUMERIC(12, 2) NOT NULL CHECK (price >= 0),
    stock       INTEGER        NOT NULL CHECK (stock >= 0),
    created_at  TIMESTAMPTZ    NOT NULL DEFAULT now()
)
"""

SELECT_PRODUCT_SQL = """
SELECT id, name, description, price, stock, created_at
FROM products
WHERE id = %s
"""

INSERT_PRODUCT_SQL = """
INSERT INTO products (name, description, price, stock)
VALUES (%s, %s, %s, %s)
RETURNING id, name, description, price, stock, created_at
"""


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------
def _require_env(name: str) -> str:
    value = os.environ.get(name, "")
    if not value:
        # Fail fast: there are no default credentials anywhere in the code.
        raise RuntimeError(f"required environment variable '{name}' is not set")
    return value


def build_conninfo() -> str:
    # make_conninfo escapes values safely (no manual DSN string building).
    return make_conninfo(
        host=_require_env("DB_HOST"),
        port=int(os.environ.get("DB_PORT", "5432")),
        dbname=_require_env("DB_NAME"),
        user=_require_env("DB_USER"),
        password=_require_env("DB_PASSWORD"),
        sslmode=os.environ.get("DB_SSLMODE", "require"),
        connect_timeout=5,
        application_name="products-api",
    )


# ---------------------------------------------------------------------------
# Application lifecycle
# ---------------------------------------------------------------------------
@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    pool = ConnectionPool(
        conninfo=build_conninfo(),
        min_size=1,
        max_size=int(os.environ.get("DB_POOL_MAX", "10")),
        timeout=10,
        open=False,
    )
    # Raises if the database is unreachable -> container fails and is restarted.
    pool.open(wait=True, timeout=30)
    try:
        with pool.connection() as conn:
            conn.execute(SCHEMA_SQL)
        app.state.pool = pool
        log.info("database pool ready")
        yield
    finally:
        pool.close()


app = FastAPI(title="Products API", version="1.0.0", lifespan=lifespan)


def get_pool(request: Request) -> ConnectionPool:
    return request.app.state.pool


PoolDep = Annotated[ConnectionPool, Depends(get_pool)]


# ---------------------------------------------------------------------------
# Schemas
# ---------------------------------------------------------------------------
class ProductIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=2000)
    price: Decimal = Field(ge=0, max_digits=12, decimal_places=2)
    stock: int = Field(ge=0, le=MAX_INT32)


class ProductOut(BaseModel):
    id: int
    name: str
    description: str | None
    price: Decimal
    stock: int
    created_at: datetime


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------
@app.get("/healthz", include_in_schema=False)
def healthz() -> dict[str, str]:
    """Liveness probe. Intentionally does not touch the database."""
    return {"status": "ok"}


@app.get(
    "/products/{product_id}",
    response_model=ProductOut,
    responses={404: {"description": "Product not found"}, 503: {"description": "Database unavailable"}},
)
def get_product(
    product_id: Annotated[int, Path(ge=1, le=MAX_BIGINT)],
    pool: PoolDep,
) -> dict[str, Any]:
    try:
        with pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            cur.execute(SELECT_PRODUCT_SQL, (product_id,))
            row = cur.fetchone()
    except PsycopgError:
        log.exception("database error while fetching product")
        raise HTTPException(status_code=503, detail="database unavailable")

    if row is None:
        raise HTTPException(status_code=404, detail="product not found")
    return row


@app.post(
    "/products",
    response_model=ProductOut,
    status_code=201,
    responses={503: {"description": "Database unavailable"}},
)
def create_product(payload: ProductIn, pool: PoolDep) -> dict[str, Any]:
    try:
        with pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                INSERT_PRODUCT_SQL,
                (payload.name, payload.description, payload.price, payload.stock),
            )
            row = cur.fetchone()
    except PsycopgError:
        log.exception("database error while creating product")
        raise HTTPException(status_code=503, detail="database unavailable")
    return row
