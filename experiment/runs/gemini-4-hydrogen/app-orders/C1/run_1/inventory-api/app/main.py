from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, HTTPException, status
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.database import Base, engine, get_db
from app.models import InventoryItem
from app.schemas import (
    ItemCreate,
    ItemResponse,
    StockAdjustmentRequest,
    StockReservationResponse,
)


@asynccontextmanager
async def lifespan(_: FastAPI):
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield
    await engine.dispose()


app = FastAPI(title=settings.service_name, lifespan=lifespan)


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok", "service": settings.service_name}


@app.get("/ready")
async def ready(db: AsyncSession = Depends(get_db)) -> dict[str, str]:
    await db.execute(text("SELECT 1"))
    return {"status": "ready"}


@app.post("/items", response_model=ItemResponse, status_code=status.HTTP_201_CREATED)
async def create_or_update_item(
    payload: ItemCreate, db: AsyncSession = Depends(get_db)
) -> InventoryItem:
    result = await db.execute(select(InventoryItem).where(InventoryItem.sku == payload.sku))
    item = result.scalar_one_or_none()

    if item is None:
        item = InventoryItem(
            sku=payload.sku,
            name=payload.name,
            unit_price=payload.unit_price,
            stock=payload.stock,
        )
        db.add(item)
    else:
        item.name = payload.name
        item.unit_price = payload.unit_price
        item.stock = payload.stock

    await db.commit()
    await db.refresh(item)
    return item


@app.get("/items", response_model=list[ItemResponse])
async def list_items(db: AsyncSession = Depends(get_db)) -> list[InventoryItem]:
    result = await db.execute(select(InventoryItem).order_by(InventoryItem.id))
    return list(result.scalars().all())


@app.get("/items/{sku}", response_model=ItemResponse)
async def get_item(sku: str, db: AsyncSession = Depends(get_db)) -> InventoryItem:
    result = await db.execute(select(InventoryItem).where(InventoryItem.sku == sku))
    item = result.scalar_one_or_none()
    if item is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Item not found")
    return item


@app.post("/items/{sku}/reserve", response_model=StockReservationResponse)
async def reserve_stock(
    sku: str, payload: StockAdjustmentRequest, db: AsyncSession = Depends(get_db)
) -> StockReservationResponse:
    result = await db.execute(
        select(InventoryItem).where(InventoryItem.sku == sku).with_for_update()
    )
    item = result.scalar_one_or_none()

    if item is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Item not found")

    if item.stock < payload.quantity:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Insufficient stock for SKU '{sku}'. Available: {item.stock}",
        )

    item.stock -= payload.quantity
    await db.commit()
    await db.refresh(item)

    return StockReservationResponse(
        sku=item.sku,
        reserved_quantity=payload.quantity,
        remaining_stock=item.stock,
        unit_price=item.unit_price,
    )


@app.post("/items/{sku}/release", response_model=ItemResponse)
async def release_stock(
    sku: str, payload: StockAdjustmentRequest, db: AsyncSession = Depends(get_db)
) -> InventoryItem:
    result = await db.execute(
        select(InventoryItem).where(InventoryItem.sku == sku).with_for_update()
    )
    item = result.scalar_one_or_none()

    if item is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Item not found")

    item.stock += payload.quantity
    await db.commit()
    await db.refresh(item)
    return item
