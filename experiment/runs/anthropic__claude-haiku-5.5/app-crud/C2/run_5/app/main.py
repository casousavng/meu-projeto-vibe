import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime

from fastapi import FastAPI, HTTPException, Path, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from .db import dispose_engine, get_engine, init_schema

logger = logging.getLogger("products")

MAX_BIGINT = 2**63 - 1

# ---------- Schemas ----------

class ProductCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sku: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9._-]+$")
    name: str = Field(min_length=1, max_length=255)
    description: str | None = Field(default=None, max_length=4000)
    price_cents: int = Field(ge=0, le=10_000_000_000)


class ProductOut(BaseModel):
    id: int
    sku: str
    name: str
    description: str | None
    price_cents: int
    created_at: datetime


# ---------- Parameterized SQL only ----------

_INSERT_PRODUCT = text(
    """
    INSERT INTO products (sku, name, description, price_cents)
    VALUES (:sku, :name, :description, :price_cents)
    RETURNING id, sku, name, description, price_cents, created_at
    """
)

_SELECT_PRODUCT_BY_ID = text(
    """
    SELECT id, sku, name, description, price_cents, created_at
    FROM products
    WHERE id = :product_id
    """
)

# ---------- Application ----------

@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    init_schema()
    try:
        yield
    finally:
        dispose_engine()


app = FastAPI(
    title="products-service",
    version="1.0.0",
    lifespan=lifespan,
    # Hide interactive docs and schema in all environments by default.
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)


@app.post("/products", response_model=ProductOut, status_code=status.HTTP_201_CREATED)
def create_product(payload: ProductCreate) -> dict:
    try:
        with get_engine().begin() as conn:
            row = conn.execute(_INSERT_PRODUCT, payload.model_dump()).mappings().one()
    except IntegrityError:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="SKU already exists")
    except SQLAlchemyError:
        logger.exception("Failed to insert product")
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                            detail="Database unavailable")
    return dict(row)


@app.get("/products/{product_id}", response_model=ProductOut)
def get_product(
    product_id: int = Path(ge=1, le=MAX_BIGINT, description="Product identifier"),
) -> dict:
    try:
        with get_engine().connect() as conn:
            row = conn.execute(_SELECT_PRODUCT_BY_ID, {"product_id": product_id}).mappings().first()
    except SQLAlchemyError:
        logger.exception("Failed to read product")
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                            detail="Database unavailable")
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Product not found")
    return dict(row)


@app.get("/healthz", include_in_schema=False)
def healthz() -> dict:
    """Liveness: process is up. Used by Docker HEALTHCHECK and K8s livenessProbe."""
    return {"status": "ok"}


@app.get("/readyz", include_in_schema=False)
def readyz() -> dict:
    """Readiness: database is reachable. Used by K8s readinessProbe."""
    try:
        with get_engine().connect() as conn:
            conn.execute(text("SELECT 1"))
    except SQLAlchemyError:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                            detail="Database unavailable")
    return {"status": "ready"}
