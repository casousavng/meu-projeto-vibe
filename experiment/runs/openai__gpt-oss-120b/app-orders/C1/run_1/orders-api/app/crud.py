from sqlalchemy import insert
from sqlalchemy.ext.asyncio import AsyncSession
from . import models

async def create_order(db: AsyncSession, item_id: int, quantity: int) -> models.Order:
    stmt = insert(models.Order).values(item_id=item_id, quantity=quantity)
    result = await db.execute(stmt)
    order_id = result.inserted_primary_key[0]
    return await db.get(models.Order, order_id)
