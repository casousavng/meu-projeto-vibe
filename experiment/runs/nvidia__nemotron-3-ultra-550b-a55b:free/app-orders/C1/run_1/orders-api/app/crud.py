from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from .models import Order, OrderStatus
from .schemas import OrderCreate
from typing import List, Optional

async def create_order(db: AsyncSession, order_in: OrderCreate, total_price: float) -> Order:
    order = Order(
        customer_name=order_in.customer_name,
        product_id=order_in.product_id,
        quantity=order_in.quantity,
        total_price=total_price,
        status=OrderStatus.PENDING
    )
    db.add(order)
    await db.commit()
    await db.refresh(order)
    return order

async def get_order(db: AsyncSession, order_id: int) -> Optional[Order]:
    result = await db.execute(select(Order).where(Order.id == order_id))
    return result.scalar_one_or_none()

async def get_orders(db: AsyncSession, skip: int = 0, limit: int = 100) -> List[Order]:
    result = await db.execute(select(Order).offset(skip).limit(limit))
    return result.scalars().all()

async def update_order_status(db: AsyncSession, order_id: int, status: OrderStatus) -> Optional[Order]:
    order = await get_order(db, order_id)
    if order:
        order.status = status
        await db.commit()
        await db.refresh(order)
    return order
