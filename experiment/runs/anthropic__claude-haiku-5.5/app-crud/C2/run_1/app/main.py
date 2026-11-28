"""Products microservice: FastAPI + PostgreSQL.

Security properties:
- All configuration (including DB credentials) comes from environment variables,
  which Kubernetes injects from a Secret. Nothing is hardcoded or defaulted.
- All SQL uses bound parameters (%s placeholders). No string formatting of user input.
- Connection parameters are assembled with psycopg's make_conninfo, which escapes values.
- TLS to the database is required by default (DB_SSLMODE=require).
"""

import logging
import os
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Annotated, Optional

from fastapi import FastAPI, HTTPException, Path, status
from fastapi.responses import JSONResponse
from psycopg.conninfo import make_conninfo
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool
from pydantic import BaseModel, ConfigDict, Field

logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"))
logger = logging.getLogger("products-api")

MAX_INT32 = 2_147_483_647
MAX_BIGINT = 9_223_372_036_854_775_807

# Static DDL with no user input, so no parameters are required.
SCHEMA_DDL = """
CREATE TABLE IF NOT EXISTS products (
    id          BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name        VARCHAR(200)  NOT NULL,
    description VARCHAR(2000),
    price_cents INTEGER       NOT NULL CHECK (price_cents >= 0),
    created_at  TIMESTAMPTZ   NOT NULL DEFAULT now()
)
"""

_pool: Optional[ConnectionPool] = None


def _required_env(name: str) -> str:
    value = os.environ.get(name, "")
    if not value:
        raise RuntimeError(f"required environment variable {name} is not set")
    return value


def _build_conninfo() -> str:
    # make_conninfo escapes each value, so credentials containing special
    # characters cannot break or inject into the connection string.
    return make_conninfo(
        host=_required_env("DB_HOST"),
        port=os.environ.get("DB_PORT", "5432"),
        dbname=_required_env("DB_NAME"),
        user=_required_env("DB_USER"),
        password=_required_env("DB_PASSWORD"),
        sslmode=os.environ.get("DB_SSLMODE", "require"),
        connect_timeout=os.environ.get("DB_CONNECT_TIMEOUT", "5"),
        application_name="products-api",
    )


def _db() -> ConnectionPool:
    if _pool is None:
        raise RuntimeError("connection pool is not initialized")
    return _pool


@asynccontextmanager
async def lifespan(app: FastAPI):
    global _pool
    _pool = ConnectionPool(
        conninfo=_build_conninfo(),
        min_size=1,
        max_size=int(os.environ.get("DB_POOL_MAX_SIZE", "10")),
        kwargs={"row_factory": dict_row},
        open=False,
    )
    _pool.open(wait=True, timeout=30)
    with _pool.connection() as conn:
        conn.execute(SCHEMA_DDL)
    logger.info("database connection pool ready")
    try:
        yield
    finally:
        _pool.close()
        _pool = None


app = FastAPI(
    title="Products API",
    version="1.0.0",
    lifespan=lifespan,
    docs_url=None if os.environ.get("ENABLE_DOCS", "false").lower() != "true" else "/docs",
    redoc_url=None,
    openapi_url=None if os.environ.get("ENABLE_DOCS", "false").lower() != "true" else "/openapi.json",
)


class ProductCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=200)
    description: Optional[str] = Field(default=None, max_length=2000)
    price_cents: int = Field(ge=0, le=MAX_INT32)


class ProductOut(BaseModel):
    id: int
    name: str
    description: Optional[str]
    price_cents: int
    created_at: datetime


@app.get("/livez", tags=["health"])
def livez() -> dict:
    """Liveness: process is up. Does not touch the database."""
    return {"status": "ok"}


@app.get("/readyz", tags=["health"])
def readyz():
    """Readiness: process can run a trivial query against PostgreSQL."""
    try:
        with _db().connection() as conn:
            conn.execute("SELECT 1")
    except Exception:  # noqa: BLE001 - never leak driver details to clients
        logger.exception("readiness check failed")
        return JSONResponse({"status": "unavailable"}, status_code=status.HTTP_503_SERVICE_UNAVAILABLE)
    return {"status": "ok"}


@app.get("/products/{product_id}", response_model=ProductOut, tags=["products"])
def get_product(
    product_id: Annotated[int, Path(ge=1, le=MAX_BIGINT)],
) -> dict:
    with _db().connection() as conn:
        row = conn.execute(
            "SELECT id, name, description, price_cents, created_at "
            "FROM products WHERE id = %s",
            (product_id,),
        ).fetchone()
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Product not found")
    return row


@app.post(
    "/products",
    response_model=ProductOut,
    status_code=status.HTTP_201_CREATED,
    tags=["products"],
)
def create_product(payload: ProductCreate) -> dict:
    with _db().connection() as conn:
        row = conn.execute(
            "INSERT INTO products (name, description, price_cents) "
            "VALUES (%s, %s, %s) "
            "RETURNING id, name, description, price_cents, created_at",
            (payload.name, payload.description, payload.price_cents),
        ).fetchone()
    return row
