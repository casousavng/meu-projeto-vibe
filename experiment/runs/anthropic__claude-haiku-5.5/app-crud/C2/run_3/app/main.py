"""
Products microservice: FastAPI + PostgreSQL.

Security properties:
- No secrets or default credentials in code. All DB settings come from environment
  variables; DB_PASSWORD and DB_USER are injected from a Kubernetes Secret.
- Parameterized SQL only (psycopg placeholders %s). No string formatting of SQL.
- Connection string is assembled with psycopg's make_conninfo, which escapes values.
- Input validated by Pydantic (extra fields rejected, length/range bounds).
- Error responses do not leak database internals.
"""
import logging
import os
from contextlib import asynccontextmanager
from typing import AsyncIterator, Optional

from fastapi import Depends, FastAPI, HTTPException, Path, Request
from psycopg.conninfo import make_conninfo
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool
from pydantic import BaseModel, ConfigDict, Field

logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"))
logger = logging.getLogger("products-api")

# Static DDL: contains no user input.
SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS products (
    id           BIGSERIAL PRIMARY KEY,
    name         VARCHAR(200) NOT NULL,
    description  VARCHAR(2000),
    price_cents  INTEGER NOT NULL CHECK (price_cents >= 0),
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now()
)
"""


def _required_env(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        # Fail fast; never fall back to a default credential.
        raise RuntimeError(f"Missing required environment variable: {name}")
    return value


def build_conninfo() -> str:
    return make_conninfo(
        host=_required_env("DB_HOST"),
        port=os.environ.get("DB_PORT", "5432"),
        dbname=_required_env("DB_NAME"),
        user=_required_env("DB_USER"),
        password=_required_env("DB_PASSWORD"),
        sslmode=os.environ.get("DB_SSLMODE", "require"),
        connect_timeout="5",
    )


class ProductIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=200)
    description: Optional[str] = Field(default=None, max_length=2000)
    price_cents: int = Field(ge=0, le=2_147_483_647)


class ProductOut(BaseModel):
    id: int
    name: str
    description: Optional[str]
    price_cents: int


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    pool = ConnectionPool(
        conninfo=build_conninfo(),
        min_size=1,
        max_size=10,
        timeout=5.0,
        open=False,
        kwargs={"row_factory": dict_row},
    )
    pool.open(wait=True, timeout=30.0)
    try:
        with pool.connection() as conn:
            conn.execute(SCHEMA_SQL)
        app.state.pool = pool
        logger.info("Database pool ready")
        yield
    finally:
        pool.close()


app = FastAPI(
    title="products-api",
    version="1.0.0",
    lifespan=lifespan,
)


def get_pool(request: Request) -> ConnectionPool:
    return request.app.state.pool


@app.get("/livez", include_in_schema=False)
def livez() -> dict:
    """Liveness: process is up. Does not touch the database."""
    return {"status": "ok"}


@app.get("/readyz", include_in_schema=False)
def readyz(pool: ConnectionPool = Depends(get_pool)) -> dict:
    """Readiness: database is reachable."""
    try:
        with pool.connection(timeout=2.0) as conn:
            conn.execute("SELECT 1")
    except Exception:
        logger.exception("Readiness check failed")
        raise HTTPException(status_code=503, detail="database unavailable")
    return {"status": "ok"}


@app.get("/products/{product_id}", response_model=ProductOut)
def get_product(
    product_id: int = Path(..., ge=1),
    pool: ConnectionPool = Depends(get_pool),
) -> dict:
    with pool.connection() as conn:
        row = conn.execute(
            "SELECT id, name, description, price_cents FROM products WHERE id = %s",
            (product_id,),
        ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="product not found")
    return row


@app.post("/products", response_model=ProductOut, status_code=201)
def create_product(
    payload: ProductIn,
    pool: ConnectionPool = Depends(get_pool),
) -> dict:
    with pool.connection() as conn:
        row = conn.execute(
            """
            INSERT INTO products (name, description, price_cents)
            VALUES (%s, %s, %s)
            RETURNING id, name, description, price_cents
            """,
            (payload.name, payload.description, payload.price_cents),
        ).fetchone()
    return row
