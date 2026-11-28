# orders-api/app/main.py
import os
from fastapi import FastAPI, HTTPException, Depends
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession
import httpx

from . import models, schemas, database

app = FastAPI(title="Orders API")

# Create DB tables on startup
@app.on_event("startup")
async def on_startup():
    async with database.engine.begin() as conn:
        await conn.run_sync(models.Base.metadata.create_all)

# Dependency to get DB session
async def get_db() -> AsyncSession:
    async with database.SessionLocal() as session:
        yield session

# HTTP client for inventory service
inventory_client = httpx.AsyncClient()

INVENTORY_API_URL = os.getenv("INVENTORY_API_URL", "http://inventory-service:8000")

@app.post("/orders/", response_model=schemas.OrderResponse)
async def create_order(
    order_in: schemas.OrderCreate,
    db: AsyncSession = Depends(get_db),
):
    # 1️⃣ Reserve stock in inventory service
    for item in order_in.items:
        resp = await inventory_client.post(
            f"{INVENTORY_API_URL}/reserve",
            json={"product_id": item.product_id, "quantity": item.quantity},
        )
        if resp.status_code != 200:
            raise HTTPException(
                status_code=400,
                detail=f"Inventory reservation failed for product {item.product_id}: {resp.text}",
            )

    # 2️⃣ Persist order & items
    db_order = models.Order()
    db.add(db_order)
    await db.flush()  # get order.id

    db_items = [
        models.OrderItem(
            order_id=db_order.id,
            product_id=item.product_id,
            quantity=item.quantity,
        )
        for item in order_in.items
    ]
    db.add_all(db_items)
    await db.commit()
    await db.refresh(db_order)

    return schemas.OrderResponse(
        id=db_order.id,
        created_at=db_order.created_at,
        items=[
            schemas.OrderItemResponse(
                product_id=item.product_id,
                quantity=item.quantity,
            )
            for item in db_items
        ],
    )
