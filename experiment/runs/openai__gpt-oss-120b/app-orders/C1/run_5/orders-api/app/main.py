import os
import httpx
from fastapi import FastAPI, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession
from . import models, schemas, database

app = FastAPI(title="Orders API")

# Ensure tables are created at startup
@app.on_event("startup")
async def on_startup():
    async with database.engine.begin() as conn:
        await conn.run_sync(models.Base.metadata.create_all)

INVENTORY_URL = os.getenv("INVENTORY_URL", "http://inventory-api:8000")

@app.post("/orders", response_model=schemas.OrderRead, status_code=status.HTTP_201_CREATED)
async def create_order(
    order_in: schemas.OrderCreate,
    db: AsyncSession = Depends(database.get_db),
):
    # 1️⃣ Verify stock with inventory‑api
    async with httpx.AsyncClient() as client:
        resp = await client.get(f"{INVENTORY_URL}/items/{order_in.item_id}")
    if resp.status_code != 200:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Item not found in inventory",
        )
    item = resp.json()
    if item["quantity"] < order_in.quantity:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Insufficient stock",
        )

    # 2️⃣ Reserve stock (simple decrement)
    async with httpx.AsyncClient() as client:
        adjust_resp = await client.put(
            f"{INVENTORY_URL}/items/{order_in.item_id}/adjust",
            json={"delta": -order_in.quantity},
        )
    if adjust_resp.status_code != 200:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to reserve stock",
        )

    # 3️⃣ Persist order
    new_order = models.Order(
        item_id=order_in.item_id,
        quantity=order_in.quantity,
        status="confirmed",
    )
    db.add(new_order)
    await db.commit()
    await db.refresh(new_order)
    return new_order
