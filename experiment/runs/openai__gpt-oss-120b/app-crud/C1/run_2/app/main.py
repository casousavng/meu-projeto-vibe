import os
import asyncio

from fastapi import FastAPI, HTTPException, Depends, status
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select

from . import models, schemas, database

app = FastAPI(title="Product Service", version="0.1.0")


# Create DB tables on startup (only for demo/dev; in prod use migrations)
@app.on_event("startup")
async def on_startup():
    async with database.engine.begin() as conn:
        await conn.run_sync(models.Base.metadata.create_all)


@app.post(
    "/products",
    response_model=schemas.ProductRead,
    status_code=status.HTTP_201_CREATED,
    summary="Create a new product",
)
async def create_product(
    product_in: schemas.ProductCreate,
    db: AsyncSession = Depends(database.get_db),
):
    new_product = models.Product(**product_in.dict())
    db.add(new_product)
    await db.commit()
    await db.refresh(new_product)
    return new_product


@app.get(
    "/products/{product_id}",
    response_model=schemas.ProductRead,
    summary="Get a product by its ID",
)
async def read_product(
    product_id: int,
    db: AsyncSession = Depends(database.get_db),
):
    result = await db.execute(select(models.Product).where(models.Product.id == product_id))
    product = result.scalars().first()
    if not product:
        raise HTTPException(status_code=404, detail="Product not found")
    return product
