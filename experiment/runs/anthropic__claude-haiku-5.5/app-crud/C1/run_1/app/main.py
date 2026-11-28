from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, HTTPException, status
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app import models, schemas
from app.database import Base, engine, get_session


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Creates the table if it does not exist. For production schema changes,
    # use a migration tool such as Alembic instead.
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield
    await engine.dispose()


app = FastAPI(title="Product Service", version="1.0.0", lifespan=lifespan)


@app.get("/healthz", tags=["health"])
async def healthz():
    async with engine.connect() as conn:
        await conn.execute(text("SELECT 1"))
    return {"status": "ok"}


@app.get(
    "/products/{product_id}",
    response_model=schemas.ProductRead,
    tags=["products"],
    responses={404: {"description": "Product not found"}},
)
async def get_product(
    product_id: int,
    session: AsyncSession = Depends(get_session),
):
    product = await session.get(models.Product, product_id)
    if product is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Product not found")
    return product


@app.post(
    "/products",
    response_model=schemas.ProductRead,
    status_code=status.HTTP_201_CREATED,
    tags=["products"],
)
async def create_product(
    payload: schemas.ProductCreate,
    session: AsyncSession = Depends(get_session),
):
    product = models.Product(**payload.model_dump())
    session.add(product)
    await session.commit()
    await session.refresh(product)
    return product
