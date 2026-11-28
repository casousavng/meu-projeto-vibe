import os
from fastapi import FastAPI, HTTPException, Depends
from pydantic import BaseModel
import httpx
from sqlalchemy.ext.asyncio import AsyncSession
from . import models, schemas, database, crud

app = FastAPI(title="Orders API")

# Dependency to get DB session
async def get_db() -> AsyncSession:
    async with database.async_session() as session:
        yield session

INVENTORY_URL = os.getenv("INVENTORY_URL", "http://inventory-service:8000")

class OrderCreate(BaseModel):
    item_id: int
    quantity: int

@app.post("/orders", response_model=schemas.OrderRead)
async def create_order(
    order: OrderCreate,
    db: AsyncSession = Depends(get_db)
):
    # 1. Check inventory
    async with httpx.AsyncClient() as client:
        resp = await client.get(f"{INVENTORY_URL}/items/{order.item_id}")
        if resp.status_code != 200:
            raise HTTPException(status_code=404, detail="Item not found in inventory")
        item = resp.json()
        if item["stock"] < order.quantity:
            raise HTTPException(status_code=400, detail="Insufficient stock")

        # 2. Reserve stock
        update_resp = await client.patch(
            f"{INVENTORY_URL}/items/{order.item_id}",
            json={"delta": -order.quantity},
        )
        if update_resp.status_code != 200:
            raise HTTPException(status_code=500, detail="Failed to reserve stock")

    # 3. Persist order
    db_order = await crud.create_order(db, order.item_id, order.quantity)
    await db.commit()
    await db.refresh(db_order)
    return db_order
