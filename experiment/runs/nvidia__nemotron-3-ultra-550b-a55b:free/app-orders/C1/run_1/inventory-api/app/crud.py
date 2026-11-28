from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, update
from sqlalchemy.exc import NoResultFound
from .models import Product
from .schemas import ProductCreate, ProductUpdate
from typing import List, Optional

async def create_product(db: AsyncSession, product_in: ProductCreate) -> Product:
    product = Product(**product_in.model_dump())
    db.add(product)
    await db.commit()
    await db.refresh(product)
    return product

async def get_product(db: AsyncSession, product_id: int) -> Optional[Product]:
    result = await db.execute(select(Product).where(Product.id == product_id))
    return result.scalar_one_or_none()

async def get_products(db: AsyncSession, skip: int = 0, limit: int = 100) -> List[Product]:
    result = await db.execute(select(Product).offset(skip).limit(limit))
    return result.scalars().all()

async def update_product(db: AsyncSession, product_id: int, product_in: ProductUpdate) -> Optional[Product]:
    product = await get_product(db, product_id)
    if not product:
        return None
    update_data = product_in.model_dump(exclude_unset=True)
    for field, value in update_data.items():
        setattr(product, field, value)
    await db.commit()
    await db.refresh(product)
    return product

async def check_and_reserve_stock(db: AsyncSession, product_id: int, quantity: int) -> bool:
    """Atomically check and reserve stock (decrease stock_quantity). Returns True if successful."""
    # Use a single UPDATE with WHERE to ensure atomicity
    stmt = (
        update(Product)
        .where(Product.id == product_id)
        .where(Product.stock_quantity >= quantity)
        .values(stock_quantity=Product.stock_quantity - quantity)
        .execution_options(synchronize_session="fetch")
    )
    result = await db.execute(stmt)
    await db.commit()
    return result.rowcount > 0

async def release_stock(db: AsyncSession, product_id: int, quantity: int) -> bool:
    """Increase stock_quantity (release reservation)."""
    stmt = (
        update(Product)
        .where(Product.id == product_id)
        .values(stock_quantity=Product.stock_quantity + quantity)
        .execution_options(synchronize_session="fetch")
    )
    result = await db.execute(stmt)
    await db.commit()
    return result.rowcount > 0
