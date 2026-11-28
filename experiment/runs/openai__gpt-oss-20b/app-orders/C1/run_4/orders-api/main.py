import os
from fastapi import FastAPI, HTTPException, Depends
from sqlalchemy.ext.asyncio import AsyncSession
import httpx

from . import crud, schemas, database

app = FastAPI(title="Orders API")

# Dependency to get DB session
async def get_db() -> AsyncSession:
    async with database.async_session() as session:
        yield session

# Inventory service URL (e.g., http://inventory-api:8000)
INVENTORY_URL = os.getenv("INVENTORY_SERVICE_URL", "http://inventory-api:8000")

@app.post("/orders", response_model=schemas.OrderRead)
async def create_order(order: schemas.OrderCreate, db: AsyncSession = Depends(get_db)):
    # Check inventory
    async with httpx.AsyncClient() as client:
        resp = await client.get(f"{INVENTORY_URL}/inventory/{order.product_id}")
    if resp.status_code != 200:
        raise HTTPException(status_code=404, detail="Product not found in inventory")
    inventory = resp.json()
    if inventory["quantity"] < order.quantity:
        raise HTTPException(status_code=400, detail="Insufficient stock")

    # Persist order
    db_order = await crud.create_order(db, order)
    return db_order

@app.get("/orders/{order_id}", response_model=schemas.OrderRead)
async def read_order(order_id: int, db: AsyncSession = Depends(get_db)):
    db_order = await crud.get_order(db, order_id)
    if not db_order:
        raise HTTPException(status_code=404, detail="Order not found")
    return db_order
