import os
from fastapi import FastAPI, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession
from . import crud, schemas, database, models

app = FastAPI(title="Products Service", version="1.0.0")

# Create tables on startup
@app.on_event("startup")
async def on_startup():
    async with database.engine.begin() as conn:
        await conn.run_sync(models.Base.metadata.create_all)


@app.post("/products", response_model=schemas.ProductRead, status_code=status.HTTP_201_CREATED)
async def create_product(
    product_in: schemas.ProductCreate,
    db: AsyncSession = Depends(database.get_session),
):
    product = await crud.create_product(db, product_in)
    return product


@app.get("/products/{product_id}", response_model=schemas.ProductRead)
async def read_product(
    product_id: int,
    db: AsyncSession = Depends(database.get_session),
):
    product = await crud.get_product(db, product_id)
    if not product:
        raise HTTPException(status_code=404, detail="Product not found")
    return product
