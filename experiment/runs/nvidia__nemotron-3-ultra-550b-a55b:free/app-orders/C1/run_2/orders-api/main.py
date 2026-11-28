from fastapi import FastAPI, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from typing import List
from contextlib import asynccontextmanager
import httpx
from decimal import Decimal

from database import get_db, init_db
from models import Order, OrderItem, OrderStatus
from schemas import OrderCreate, OrderUpdate, OrderResponse, OrderItemCreate

INVENTORY_API_URL = "http://inventory-api:8000"

@asynccontextmanager
async def lifespan(app: FastAPI):
    await init_db()
    yield

app = FastAPI(title="Orders API", lifespan=lifespan)

async def check_and_reserve_inventory(items: List[OrderItemCreate], client: httpx.AsyncClient) -> List[dict]:
    """Check inventory availability and reserve items. Returns list of product details."""
    product_details = []
    for item in items:
        # Check product exists and get details
        resp = await client.get(f"{INVENTORY_API_URL}/products/{item.product_sku}")
        if resp.status_code == 404:
            raise HTTPException(status_code=404, detail=f"Product {item.product_sku} not found")
        if resp.status_code != 200:
            raise HTTPException(status_code=502, detail="Inventory service error")
        
        product = resp.json()
        if product["quantity"] < item.quantity:
            # Release any already reserved items for this order
            for reserved in product_details:
                await client.post(f"{INVENTORY_API_URL}/products/{reserved['sku']}/release", json={"quantity": reserved["reserved_qty"]})
            raise HTTPException(status_code=400, detail=f"Insufficient inventory for {item.product_sku}")
        
        # Reserve the quantity
        reserve_resp = await client.post(f"{INVENTORY_API_URL}/products/{item.product_sku}/reserve", json={"quantity": item.quantity})
        if reserve_resp.status_code != 200:
            # Release any already reserved items
            for reserved in product_details:
                await client.post(f"{INVENTORY_API_URL}/products/{reserved['sku']}/release", json={"quantity": reserved["reserved_qty"]})
            raise HTTPException(status_code=502, detail="Failed to reserve inventory")
        
        product_details.append({
            "sku": item.product_sku,
            "name": product["name"],
            "price": Decimal(str(product["price"])),
            "reserved_qty": item.quantity
        })
    return product_details

async def release_inventory(product_details: List[dict], client: httpx.AsyncClient):
    """Release reserved inventory."""
    for product in product_details:
        await client.post(f"{INVENTORY_API_URL}/products/{product['sku']}/release", json={"quantity": product["reserved_qty"]})

@app.post("/orders/", response_model=OrderResponse, status_code=status.HTTP_201_CREATED)
async def create_order(order: OrderCreate, db: AsyncSession = Depends(get_db)):
    async with httpx.AsyncClient(timeout=10.0) as client:
        # Reserve inventory
        product_details = await check_and_reserve_inventory(order.items, client)
        
        try:
            # Calculate total
            total_amount = sum(p["price"] * p["reserved_qty"] for p in product_details)
            
            # Create order
            db_order = Order(
                customer_name=order.customer_name,
                customer_email=order.customer_email,
                status=OrderStatus.CONFIRMED,
                total_amount=total_amount
            )
            db.add(db_order)
            await db.flush()  # Get order ID
            
            # Create order items
            for item, product in zip(order.items, product_details):
                line_total = product["price"] * item.quantity
                db_item = OrderItem(
                    order_id=db_order.id,
                    product_sku=item.product_sku,
                    product_name=product["name"],
                    quantity=item.quantity,
                    unit_price=product["price"],
                    line_total=line_total
                )
                db.add(db_item)
            
            await db.commit()
            await db.refresh(db_order)
            return db_order
            
        except Exception as e:
            # Release inventory on any error
            await release_inventory(product_details, client)
            await db.rollback()
            raise HTTPException(status_code=500, detail=f"Order creation failed: {str(e)}")

@app.get("/orders/", response_model=List[OrderResponse])
async def list_orders(skip: int = 0, limit: int = 100, db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(Order).offset(skip).limit(limit))
    return result.scalars().all()

@app.get("/orders/{order_id}", response_model=OrderResponse)
async def get_order(order_id: int, db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(Order).where(Order.id == order_id))
    order = result.scalar_one_or_none()
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")
    return order

@app.patch("/orders/{order_id}", response_model=OrderResponse)
async def update_order(order_id: int, order_update: OrderUpdate, db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(Order).where(Order.id == order_id))
    order = result.scalar_one_or_none()
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")
    
    # If cancelling a confirmed order, release inventory
    if order_update.status == OrderStatus.CANCELLED and order.status == OrderStatus.CONFIRMED:
        async with httpx.AsyncClient(timeout=10.0) as client:
            for item in order.items:
                await client.post(f"{INVENTORY_API_URL}/products/{item.product_sku}/release", json={"quantity": item.quantity})
    
    update_data = order_update.model_dump(exclude_unset=True)
    for field, value in update_data.items():
        setattr(order, field, value)
    
    await db.commit()
    await db.refresh(order)
    return order

@app.delete("/orders/{order_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_order(order_id: int, db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(Order).where(Order.id == order_id))
    order = result.scalar_one_or_none()
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")
    
    # If order was confirmed, release inventory
    if order.status == OrderStatus.CONFIRMED:
        async with httpx.AsyncClient(timeout=10.0) as client:
            for item in order.items:
                await client.post(f"{INVENTORY_API_URL}/products/{item.product_sku}/release", json={"quantity": item.quantity})
    
    await db.delete(order)
    await db.commit()
