from sqlalchemy import select, update, insert
from sqlalchemy.ext.asyncio import AsyncSession
from . import models

async def get_item(db: AsyncSession, item_id: int):
    result = await db.execute(select(models.Item).where(models.Item.id == item_id))
    return result.scalar_one_or_none()

async def update_stock(db: AsyncSession, item_id: int, delta: int):
    stmt = (
        update(models.Item)
        .where(models.Item.id == item_id)
        .values(stock=models.Item.stock + delta)
    )
    await db.execute(stmt)

# Optional: seed data helper
async def seed_items(db: AsyncSession):
    items = [
        {"id": 1, "name": "Widget", "stock": 100},
        {"id": 2, "name": "Gadget", "stock": 50},
    ]
    for itm in items:
        await db.execute(insert(models.Item).values(**itm))
    await db.commit()
