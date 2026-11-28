# inventory-api/app/main.py
import os
from fastapi import FastAPI, HTTPException, Depends
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, update
from sqlalchemy.exc import NoResultFound

from . import models, schemas, database

app = FastAPI(title="Inventory API")

@app.on_event("startup")
async def on_startup():
    async with database.engine.begin() as conn:
        await conn.run_sync(models.Base.metadata.create_all)

async def get_db() -> AsyncSession:
    async with database.SessionLocal() as session:
        yield session

@app.post("/products/", response_model=schemas.ProductResponse)
async def create_product(
    product_in: schemas.ProductCreate,
    db: AsyncSession = Depends(get_db),
):
    db_product = models.Product(name=product_in.name, quantity=product_in.quantity)
    db.add(db_product)
    await db.commit()
    await db.refresh(db_product)
    return db_product

@app.get("/products/{product_id}", response_model=schemas.ProductResponse)
async def get_product(product_id: int, db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(models.Product).where(models.Product.id == product_id))
    product = result.scalar_one_or_none()
    if not product:
        raise HTTPException(status_code=404, detail="Product not found")
    return product

@app.post("/reserve")
async def reserve_stock(
    reservation: schemas.ReservationRequest,
    db: AsyncSession = Depends(get_db),
):
    async with db.begin():
        result = await db.execute(
            select(models.Product).where(models.Product.id == reservation.product_id).with_for_update()
        )
        product = result.scalar_one_or_none()
        if not product:
            raise HTTPException(status_code=404, detail="Product not found")
        if product.quantity < reservation.quantity:
            raise HTTPException(status_code=400, detail="Insufficient stock")
        product.quantity -= reservation.quantity
        db.add(product)
    return {"detail": "Reservation successful"}
