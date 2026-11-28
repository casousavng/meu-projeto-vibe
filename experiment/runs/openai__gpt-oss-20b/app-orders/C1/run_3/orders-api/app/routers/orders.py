import httpx
import os
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession
from app import crud, schemas
from app.database import get_session

router = APIRouter()

INVENTORY_API_URL = os.getenv("INVENTORY_API_URL", "http://inventory-api:8000")

@router.post("/", response_model=schemas.OrderResponse)
async def create_order(order_in: schemas.OrderCreate, db: AsyncSession = Depends(get_session)):
    # Check inventory
    async with httpx.AsyncClient() as client:
        resp = await client.get(f"{INVENTORY_API_URL}/inventory/{order_in.item_id}")
        if resp.status_code != 200:
            raise HTTPException(status_code=404, detail="Item not found in inventory")
        inventory = resp.json()
        if inventory["quantity"] < order_in.quantity:
            raise HTTPException(status_code=400, detail="Insufficient stock")

        # Reserve stock
        reserve_resp = await client.post(
            f"{INVENTORY_API_URL}/inventory/{order_in.item_id}/reserve",
            json={"quantity": order_in.quantity},
        )
        if reserve_resp.status_code != 200:
            raise HTTPException(status_code=reserve_resp.status_code, detail=reserve_resp.text)

    # Persist order
    order = await crud.create_order(db, order_in)
    order.status = "completed"
    await db.commit()
    await db.refresh(order)
    return order
