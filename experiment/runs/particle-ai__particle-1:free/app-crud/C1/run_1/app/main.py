"""FastAPI application exposing the products endpoints."""

import logging
from contextlib import asynccontextmanager
from uuid import UUID

from fastapi import Depends, FastAPI, HTTPException, status
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from .db import Base, engine, get_session
from .models import Product
from .schemas import ProductCreate, ProductRead

logger = logging.getLogger("products_api")
logging.basicConfig(level=logging.INFO)


@asynccontextmanager
async def lifespan(_: FastAPI):
    # For production, replace with Alembic migrations run as an init job.
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    logger.info("Database schema ready")
    try:
        yield
    finally:
        await engine.dispose()


app = FastAPI(
    title="Products API",
    version="1.0.0",
    description="Minimal product catalog microservice backed by PostgreSQL.",
    lifespan=lifespan,
)


@app.get("/healthz", tags=["ops"])
async def healthz() -> dict[str, str]:
    """Liveness/readiness probe endpoint."""
    return {"status": "ok"}


@app.get(
    "/products/{product_id}",
    response_model=ProductRead,
    status_code=status.HTTP_200_OK,
    tags=["products"],
)
async def get_product(
    product_id: UUID,
    session: AsyncSession = Depends(get_session),
) -> Product:
    try:
        product = await session.get(Product, product_id)
    except SQLAlchemyError:
        logger.exception("Failed to fetch product %s", product_id)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database unavailable",
        )

    if product is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Product not found"
        )
    return product


@app.post(
    "/products",
    response_model=ProductRead,
    status_code=status.HTTP_201_CREATED,
    tags=["products"],
)
async def create_product(
    payload: ProductCreate,
    session: AsyncSession = Depends(get_session),
) -> Product:
    product = Product(**payload.model_dump())
    session.add(product)
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Product conflicts with an existing record",
        )
    except SQLAlchemyError:
        await session.rollback()
        logger.exception("Failed to create product")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database unavailable",
        )

    await session.refresh(product)
    return product
