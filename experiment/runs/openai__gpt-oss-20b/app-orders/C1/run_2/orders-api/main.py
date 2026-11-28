import os
import httpx
from fastapi import FastAPI, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession
from . import models, schemas, crud, database

app = FastAPI(title="Orders API")

# Dependency
async def get_db():
    async for db in database.get_db():
        yield db

# Inventory service URL
INVENTORY_URL = os.getenv("INVENTORY_URL", "http://inventory-api:8000")

@app.on_event("startup")
async def startup():
    # Create tables
    async with database.engine.begin() as conn:
        await conn.run_sync(models.Base.metadata.create_all)

@app.post("/orders", response_model=schemas.OrderOut, status_code=status.HTTP_201_CREATED)
async def create_order(order_in: schemas.OrderCreate, db: AsyncSession = Depends(get_db)):
    # Validate inventory
    async with httpx.AsyncClient() as client:
        for item in order_in.items:
            # Check stock
            resp = await client.get(f"{INVENTORY_URL}/inventory/{item.item_id}")
            if resp.status_code != 200:
                raise HTTPException(status_code=404, detail=f"Item {item.item_id} not found")
            data = resp.json()
            if data["quantity"] < item.quantity:
                raise HTTPException(status_code=400, detail=f"Insufficient stock for item {item.item_id}")

            # Reserve stock
            reserve_resp = await client.post(
                f"{INVENTORY_URL}/inventory/{item.item_id}/reserve",
                json={"quantity": item.quantity},
            )
            if reserve_resp.status_code != 200:
                raise HTTPException(status_code=reserve_resp.status_code, detail=reserve_resp.text)

    # Persist order
    order = await crud.create_order(db, order_in)
    return order

@app.get("/orders/{order_id}", response_model=schemas.OrderOut)
async def read_order(order_id: int, db: AsyncSession = Depends(get_db)):
    order = await crud.get_order(db, order_id)
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")
    return order
