from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select
from . import models, schemas

async def create_order(db: AsyncSession, order_in: schemas.OrderCreate):
    order = models.Order(customer_name=order_in.customer_name)
    db.add(order)
    await db.flush()  # get order.id

    for item in order_in.items:
        order_item = models.OrderItem(
            order_id=order.id,
            item_id=item.item_id,
            quantity=item.quantity,
        )
        db.add(order_item)

    await db.commit()
    await db.refresh(order)
    return order

async def get_order(db: AsyncSession, order_id: int):
    result = await db.execute(select(models.Order).where(models.Order.id == order_id))
    return result.scalar_one_or_none()
