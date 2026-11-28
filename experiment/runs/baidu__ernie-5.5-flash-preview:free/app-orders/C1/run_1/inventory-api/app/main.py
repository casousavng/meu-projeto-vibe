"""inventory-api: product catalogue and stock levels."""

import logging
import os
from contextlib import asynccontextmanager
from decimal import Decimal

from fastapi import Depends, FastAPI, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import schemas
from .db import Base, SessionLocal, engine, get_db
from .models import Product

logger = logging.getLogger("inventory-api")

SEED_DEMO_DATA = os.getenv("SEED_DEMO_DATA", "true").lower() in {"1", "true", "yes"}

DEMO_PRODUCTS = [
    {"sku": "SKU-WIDGET", "name": "Widget", "stock": 100, "price": Decimal("9.99")},
    {"sku": "SKU-GADGET", "name": "Gadget", "stock": 25, "price": Decimal("49.50")},
    {"sku": "SKU-GIZMO", "name": "Gizmo", "stock": 0, "price": Decimal("4.25")},
]


def _seed() -> None:
    with SessionLocal() as db:
        if db.scalar(select(Product.id).limit(1)) is not None:
            return
        db.add_all([Product(**p) for p in DEMO_PRODUCTS])
        db.commit()
        logger.info("seeded %d demo products", len(DEMO_PRODUCTS))


@asynccontextmanager
async def lifespan(_: FastAPI):
    # Demo convenience; use Alembic in production.
    Base.metadata.create_all(bind=engine)
    if SEED_DEMO_DATA:
        _seed()
    yield


app = FastAPI(title="inventory-api", version="1.0.0", lifespan=lifespan)


# --------------------------------------------------------------------------- ops
@app.get("/healthz", tags=["ops"])
def healthz() -> dict[str, str]:
    """Liveness: process is up (no dependencies checked)."""
    return {"status": "ok"}


@app.get("/readyz", tags=["ops"])
def readyz(db: Session = Depends(get_db)) -> dict[str, str]:
    """Readiness: database is reachable."""
    db.execute(select(1))
    return {"status": "ready"}


# ---------------------------------------------------------------------- products
@app.get("/products", response_model=list[schemas.ProductOut], tags=["products"])
def list_products(db: Session = Depends(get_db)) -> list[Product]:
    return list(db.scalars(select(Product).order_by(Product.id)))


@app.post(
    "/products",
    response_model=schemas.ProductOut,
    status_code=status.HTTP_201_CREATED,
    tags=["products"],
)
def create_product(payload: schemas.ProductCreate, db: Session = Depends(get_db)) -> Product:
    if db.scalar(select(Product.id).where(Product.sku == payload.sku)) is not None:
        raise HTTPException(
            status.HTTP_409_CONFLICT, f"SKU '{payload.sku}' already exists"
        )
    product = Product(**payload.model_dump())
    db.add(product)
    db.commit()
    db.refresh(product)
    return product


@app.get("/products/{sku}", response_model=schemas.ProductOut, tags=["products"])
def get_product(sku: str, db: Session = Depends(get_db)) -> Product:
    product = db.scalar(select(Product).where(Product.sku == sku))
    if product is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"Unknown SKU '{sku}'")
    return product


@app.get(
    "/products/{sku}/availability",
    response_model=schemas.AvailabilityOut,
    tags=["products"],
)
def get_availability(
    sku: str,
    quantity: int = Query(1, gt=0),
    db: Session = Depends(get_db),
) -> schemas.AvailabilityOut:
    product = db.scalar(select(Product).where(Product.sku == sku))
    if product is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"Unknown SKU '{sku}'")
    return schemas.AvailabilityOut(
        sku=sku,
        requested=quantity,
        stock=product.stock,
        available=product.stock >= quantity,
    )


# ------------------------------------------------------------------------- stock
@app.post("/products/{sku}/reserve", response_model=schemas.ProductOut, tags=["stock"])
def reserve_stock(
    sku: str, payload: schemas.QuantityRequest, db: Session = Depends(get_db)
) -> Product:
    """Atomically decrement stock. 409 if there is not enough."""
    product = db.scalar(select(Product).where(Product.sku == sku).with_for_update())
    if product is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"Unknown SKU '{sku}'")
    if product.stock < payload.quantity:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            f"Insufficient stock for '{sku}': requested {payload.quantity}, "
            f"available {product.stock}",
        )
    product.stock -= payload.quantity
    db.commit()
    db.refresh(product)
    return product


@app.post("/products/{sku}/release", response_model=schemas.ProductOut, tags=["stock"])
def release_stock(
    sku: str, payload: schemas.QuantityRequest, db: Session = Depends(get_db)
) -> Product:
    """Increment stock back (compensation for a failed order)."""
    product = db.scalar(select(Product).where(Product.sku == sku).with_for_update())
    if product is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"Unknown SKU '{sku}'")
    product.stock += payload.quantity
    db.commit()
    db.refresh(product)
    return product
