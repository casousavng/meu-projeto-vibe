from fastapi import FastAPI, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession
from typing import List
import httpx

from .database import get_db, init_db
from .models import OrderStatus
from .schemas import OrderCreate, OrderRead, InventoryCheck
from .crud import create_order, get_order, get_orders, update_order_status
from .config import get_settings

settings = get_settings()

app = FastAPI(title="Orders API", version="1.0.0")

@app.on_event("startup")
async def startup():
    await init_db()

@app.post("/orders/", response_model=OrderRead, status_code=status.HTTP_201_CREATED)
async def create_new_order(order_in: OrderCreate, db: AsyncSession = Depends(get_db)):
    # Check inventory via inventory-api
    async with httpx.AsyncClient() as client:
        try:
            resp = await client.post(
                f"{settings.INVENTORY_API_URL}/inventory/check",
                json={"product_id": order_in.product_id, "quantity": order_in.quantity},
                timeout=5.0
            )
            resp.raise_for_status()
            inventory_data = InventoryCheck(**resp.json())
        except httpx.HTTPStatusError as e:
            raise HTTPException(status_code=502, detail=f"Inventory service error: {e.response.text}")
        except httpx.RequestError as e:
            raise HTTPException(status_code=503, detail=f"Inventory service unavailable: {str(e)}")

    if not inventory_data.available:
        raise HTTPException(status_code=400, detail="Insufficient inventory")

    if inventory_data.price_per_unit is None:
        raise HTTPException(status_code=500, detail="Inventory service did not return price")

    total_price = inventory_data.price_per_unit * order_in.quantity

    # Reserve inventory (decrease stock)
    async with httpx.AsyncClient() as client:
        try:
            reserve_resp = await client.post(
                f"{settings.INVENTORY_API_URL}/inventory/reserve",
                json={"product_id": order_in.product_id, "quantity": order_in.quantity},
                timeout=5.0
            )
            reserve_resp.raise_for_status()
        except httpx.HTTPStatusError as e:
            raise HTTPException(status_code=502, detail=f"Failed to reserve inventory: {e.response.text}")
        except httpx.RequestError as e:
            raise HTTPException(status_code=503, detail=f"Inventory service unavailable during reserve: {str(e)}")

    # Create order in DB
    order = await create_order(db, order_in, total_price)
    return order

@app.get("/orders/{order_id}", response_model=OrderRead)
async def read_order(order_id: int, db: AsyncSession = Depends(get_db)):
    order = await get_order(db, order_id)
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")
    return order

@app.get("/orders/", response_model=List[OrderRead])
async def list_orders(skip: int = 0, limit: int = 100, db: AsyncSession = Depends(get_db)):
    orders = await get_orders(db, skip=skip, limit=limit)
    return orders

@app.patch("/orders/{order_id}/cancel", response_model=OrderRead)
async def cancel_order(order_id: int, db: AsyncSession = Depends(get_db)):
    order = await get_order(db, order_id)
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")
    if order.status == OrderStatus.CANCELLED:
        raise HTTPException(status_code=400, detail="Order already cancelled")
    if order.status == OrderStatus.CONFIRMED:
        # Release inventory back
        async with httpx.AsyncClient() as client:
            try:
                await client.post(
                    f"{settings.INVENTORY_API_URL}/inventory/release",
                    json={"product_id": order.product_id, "quantity": order.quantity},
                    timeout=5.0
                )
            except httpx.HTTPError:
                # Log error but continue with cancellation
                pass
    order = await update_order_status(db, order_id, OrderStatus.CANCELLED)
    return order

@app.patch("/orders/{order_id}/confirm", response_model=OrderRead)
async def confirm_order(order_id: int, db: AsyncSession = Depends(get_db)):
    order = await get_order(db, order_id)
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")
    if order.status != OrderStatus.PENDING:
        raise HTTPException(status_code=400, detail="Only pending orders can be confirmed")
    order = await update_order_status(db, order_id, OrderStatus.CONFIRMED)
    return order

@app.get("/health")
async def health_check():
    return {"status": "ok"}
