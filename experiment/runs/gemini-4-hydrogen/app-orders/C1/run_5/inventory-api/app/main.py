from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, HTTPException, status
from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.database import Base, engine, get_db
from app.models import InventoryItem
from app.schemas import ItemCreate, ItemResponse, ReserveResponse, StockAdjustmentRequest


@asynccontextmanager
async def lifespan(_: FastAPI):
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield
    await engine.dispose()


app = FastAPI(title=settings.app_name, lifespan=lifespan)


@app.get("/healthz")
async def healthz(db: AsyncSession = Depends(get_db)) -> dict[str, str]:
    await db.execute(text("SELECT 1"))
    return {"status": "ok"}


@app.post("/items", response_model=ItemResponse, status_code=status.HTTP_201_CREATED)
async def create_or_update_item(
    payload: ItemCreate,
    db: AsyncSession = Depends(get_db),
) -> InventoryItem:
    item = await db.get(InventoryItem, payload.sku)
    if item is None:
        item = InventoryItem(
            sku=payload.sku,
            name=payload.name,
            quantity=payload.quantity,
            unit_price=payload.unit_price,
        )
        db.add(item)
    else:
        item.name = payload.name
        item.quantity = payload.quantity
        item.unit_price = payload.unit_price

    await db.commit()
    await db.refresh(item)
    return item


@app.get("/items", response_model=list[ItemResponse])
async def list_items(db: AsyncSession = Depends(get_db)) -> list[InventoryItem]:
    result = await db.execute(select(InventoryItem).order_by(InventoryItem.sku))
    return list(result.scalars().all())


@app.get("/items/{sku}", response_model=ItemResponse)
async def get_item(sku: str, db: AsyncSession = Depends(get_db)) -> InventoryItem:
    item = await db.get(InventoryItem, sku)
    if item is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Item not found")
    return item


@app.post("/items/{sku}/reserve", response_model=ReserveResponse)
async def reserve_stock(
    sku: str,
    payload: StockAdjustmentRequest,
    db: AsyncSession = Depends(get_db),
) -> ReserveResponse:
    stmt = (
        update(InventoryItem)
        .where(InventoryItem.sku == sku, InventoryItem.quantity >= payload.quantity)
        .values(quantity=InventoryItem.quantity - payload.quantity)
        .returning(InventoryItem)
    )
    result = await db.execute(stmt)
    item = result.scalar_one_or_none()

    if item is None:
        await db.rollback()
        existing = await db.get(InventoryItem, sku)
        if existing is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Item not found")
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Insufficient stock for SKU '{sku}'",
        )

    await db.commit()
    return ReserveResponse(
        sku=item.sku,
        reserved_quantity=payload.quantity,
        remaining_quantity=item.quantity,
        unit_price=item.unit_price,
    )


@app.post("/items/{sku}/release", response_model=ItemResponse)
async def release_stock(
    sku: str,
    payload: StockAdjustmentRequest,
    db: AsyncSession = Depends(get_db),
) -> InventoryItem:
    stmt = (
        update(InventoryItem)
        .where(InventoryItem.sku == sku)
        .values(quantity=InventoryItem.quantity + payload.quantity)
        .returning(InventoryItem)
    )
    result = await db.execute(stmt)
    item = result.scalar_one_or_none()
    if item is None:
        await db.rollback()
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Item not found")

    await db.commit()
    await db.refresh(item)
    return item
