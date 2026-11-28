import os
from fastapi import FastAPI, HTTPException, Depends
from sqlalchemy.ext.asyncio import AsyncSession
from app import schemas, models, database

app = FastAPI(title="Product Service")


# Dependency to get an async DB session
async def get_db() -> AsyncSession:
    async with database.AsyncSessionLocal() as session:
        yield session


@app.on_event("startup")
async def on_startup():
    # Create tables if they don't exist
    async with database.engine.begin() as conn:
        await conn.run_sync(models.Base.metadata.create_all)


@app.get("/products/{product_id}", response_model=schemas.ProductRead)
async def read_product(product_id: int, db: AsyncSession = Depends(get_db)):
    result = await db.get(models.Product, product_id)
    if not result:
        raise HTTPException(status_code=404, detail="Product not found")
    return schemas.ProductRead.from_orm(result)


@app.post("/products", response_model=schemas.ProductRead, status_code=201)
async def create_product(
    product: schemas.ProductCreate, db: AsyncSession = Depends(get_db)
):
    db_product = models.Product(**product.dict())
    db.add(db_product)
    await db.commit()
    await db.refresh(db_product)
    return schemas.ProductRead.from_orm(db_product)
