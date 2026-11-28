"""FastAPI application exposing the products API."""

import logging
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, HTTPException, status
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database import engine, get_db
from app.models import Base, Product
from app.schemas import ProductCreate, ProductRead

settings = get_settings()

logging.basicConfig(
    level=settings.log_level,
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)
logger = logging.getLogger("products")


@asynccontextmanager
async def lifespan(_: FastAPI):
    # Demo convenience: create tables on boot.
    # In production, replace this with Alembic migrations run as an init job.
    Base.metadata.create_all(bind=engine)
    yield


app = FastAPI(
    title=settings.app_name,
    version="1.0.0",
    lifespan=lifespan,
)


@app.get("/healthz", tags=["ops"], summary="Liveness/readiness probe")
def healthz(db: Session = Depends(get_db)) -> dict[str, str]:
    """Return 200 when the process and its database connection are healthy."""
    try:
        db.execute(text("SELECT 1"))
    except SQLAlchemyError:
        logger.exception("database health check failed")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="database unavailable",
        )
    return {"status": "ok"}


@app.post(
    "/products",
    response_model=ProductRead,
    status_code=status.HTTP_201_CREATED,
    tags=["products"],
    summary="Create a product",
)
def create_product(payload: ProductCreate, db: Session = Depends(get_db)) -> Product:
    """Persist a new product and return it."""
    product = Product(**payload.model_dump())
    db.add(product)
    try:
        db.commit()
    except SQLAlchemyError:
        db.rollback()
        logger.exception("failed to create product")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="could not create product",
        )
    db.refresh(product)
    return product


@app.get(
    "/products/{product_id}",
    response_model=ProductRead,
    tags=["products"],
    summary="Fetch a product by id",
)
def get_product(product_id: int, db: Session = Depends(get_db)) -> Product:
    """Return a single product, or 404 if it does not exist."""
    product = db.get(Product, product_id)
    if product is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"product {product_id} not found",
        )
    return product
