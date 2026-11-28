from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, HTTPException, status
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import Base, engine, get_db
from app.models import InventoryItem
from app.schemas import ItemCreate, ItemRead, ReserveResponse, StockAdjustment


@asynccontextmanager
async def lifespan(_: FastAPI):
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield
    await engine.dispose()


app = FastAPI(title="Inventory API", version="1.0.0", lifespan=lifespan)


@app.get("/health", status_code=status.HTTP_200_OK)
async def health(db: AsyncSession = Depends(get_db)) -> dict[str, str]:
    await db.execute(text("SELECT 1"))
    return {"status": "ok"}


@app.post("/items", response_model=ItemRead, status_code=status.HTTP_201_CREATED)
async def create_or_update_item(payload: ItemCreate, db: AsyncSession = Depends(get_db)) -> InventoryItem:
    item = await db.get(InventoryItem, payload.sku)
    if item is None:
        item = InventoryItem(sku=payload.sku, name=payload.name, stock=payload.stock)
        db.add(item)
    else:
        item.name = payload.name
        item.stock = payload.stock

    await db.commit()
    await db.refresh(item)
    return item


@app.get("/items/{sku}", response_model=ItemRead)
async def get_item(sku: str, db: AsyncSession = Depends(get_db)) -> InventoryItem:
    item = await db.get(InventoryItem, sku)
    if item is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"SKU '{sku}' not found")
    return item


@app.post("/items/{sku}/reserve", response_model=ReserveResponse)
async def reserve_stock(
    sku: str,
    payload: StockAdjustment,
    db: AsyncSession = Depends(get_db),
) -> ReserveResponse:
    stmt = select(InventoryItem).where(InventoryItem.sku == sku).with_for_update()
    result = await db.execute(stmt)
    item = result.scalar_one_or_none()

    if item is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"SKU '{sku}' not found")

    if item.stock < payload.quantity:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Insufficient stock for SKU '{sku}'. Available: {item.stock}, requested: {payload.quantity}",
        )

    item.stock -= payload.quantity
    await db.commit()
    await db.refresh(item)

    return ReserveResponse(sku=item.sku, reserved_quantity=payload.quantity, remaining_stock=item.stock)


@app.post("/items/{sku}/release", response_model=ItemRead)
async def release_stock(
    sku: str,
    payload: StockAdjustment,
    db: AsyncSession = Depends(get_db),
) -> InventoryItem:
    stmt = select(InventoryItem).where(InventoryItem.sku == sku).with_for_update()
    result = await db.execute(stmt)
    item = result.scalar_one_or_none()

    if item is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"SKU '{sku}' not found")

    item.stock += payload.quantity
    await db.commit()
    await db.refresh(item)
    return item
