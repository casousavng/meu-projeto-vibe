from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from . import models, schemas


async def get_product(db: AsyncSession, product_id: int) -> models.Product | None:
    result = await db.execute(select(models.Product).where(models.Product.id == product_id))
    return result.scalars().first()


async def create_product(db: AsyncSession, product_in: schemas.ProductCreate) -> models.Product:
    new_product = models.Product(**product_in.dict())
    db.add(new_product)
    await db.commit()
    await db.refresh(new_product)
    return new_product
