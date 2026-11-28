from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from .db import Base, engine, get_db
from .models import Item, Reservation


@asynccontextmanager
async def lifespan(app: FastAPI):
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield


app = FastAPI(title="inventory-api", lifespan=lifespan)


class ItemCreate(BaseModel):
    sku: str = Field(min_length=1, max_length=128)
    stock: int = Field(ge=0)


class ItemOut(BaseModel):
    sku: str
    stock: int


class ReserveRequest(BaseModel):
    quantity: int = Field(gt=0)
    reservation_id: str = Field(min_length=1, max_length=36)


@app.get("/health")
async def health():
    return {"status": "ok"}


@app.post("/items", response_model=ItemOut)
async def upsert_item(
    payload: ItemCreate,
    db: AsyncSession = Depends(get_db),
):
    item = await db.get(Item, payload.sku)
    if item is None:
        item = Item(sku=payload.sku, stock=payload.stock)
        db.add(item)
    else:
        item.stock = payload.stock

    await db.commit()
    await db.refresh(item)
    return item


@app.get("/items/{sku}", response_model=ItemOut)
async def get_item(sku: str, db: AsyncSession = Depends(get_db)):
    item = await db.get(Item, sku)
    if item is None:
        raise HTTPException(status_code=404, detail="item not found")
    return item


@app.post("/items/{sku}/reserve", response_model=ItemOut)
async def reserve_item(
    sku: str,
    payload: ReserveRequest,
    db: AsyncSession = Depends(get_db),
):
    existing = await db.get(Reservation, payload.reservation_id)
    if existing is not None:
        if existing.sku == sku and existing.quantity == payload.quantity:
            item = await db.get(Item, sku)
            if item is None:
                raise HTTPException(status_code=404, detail="item not found")
            return item
        raise HTTPException(
            status_code=409,
            detail="reservation_id already used",
        )

    result = await db.execute(
        update(Item)
        .where(Item.sku == sku, Item.stock >= payload.quantity)
        .values(stock=Item.stock - payload.quantity)
        .returning(Item)
    )
    item = result.scalar_one_or_none()

    if item is None:
        item_exists = await db.get(Item, sku)
        if item_exists is None:
            raise HTTPException(status_code=404, detail="item not found")
        raise HTTPException(status_code=409, detail="insufficient stock")

    db.add(
        Reservation(
            id=payload.reservation_id,
            sku=sku,
            quantity=payload.quantity,
        )
    )
    await db.commit()
    await db.refresh(item)
    return item


@app.post("/reservations/{reservation_id}/release")
async def release_reservation(
    reservation_id: str,
    db: AsyncSession = Depends(get_db),
):
    reservation = await db.get(Reservation, reservation_id)
    if reservation is None:
        return {"released": False}

    await db.execute(
        update(Item)
        .where(Item.sku == reservation.sku)
        .values(stock=Item.stock + reservation.quantity)
    )
    await db.delete(reservation)
    await db.commit()
    return {"released": True}
