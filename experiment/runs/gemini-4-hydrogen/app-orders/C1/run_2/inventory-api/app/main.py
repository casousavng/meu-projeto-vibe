from contextlib import asynccontextmanager
from fastapi import Depends, FastAPI, HTTPException, status
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db import Base, engine, get_db
from app.models import InventoryItem
from app.schemas import ItemCreate, ItemResponse, StockAdjustment


@asynccontextmanager
async def lifespan(_: FastAPI):
    Base.metadata.create_all(bind=engine)
    yield


app = FastAPI(title="Inventory API", version="1.0.0", lifespan=lifespan)


@app.get("/health")
def health(db: Session = Depends(get_db)) -> dict[str, str]:
    db.execute(text("SELECT 1"))
    return {"status": "ok"}


@app.post("/items", response_model=ItemResponse, status_code=status.HTTP_201_CREATED)
def create_item(payload: ItemCreate, db: Session = Depends(get_db)) -> InventoryItem:
    item = InventoryItem(sku=payload.sku, name=payload.name, quantity=payload.quantity)
    db.add(item)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Item with SKU '{payload.sku}' already exists",
        )
    db.refresh(item)
    return item


@app.get("/items", response_model=list[ItemResponse])
def list_items(db: Session = Depends(get_db)) -> list[InventoryItem]:
    return list(db.scalars(select(InventoryItem).order_by(InventoryItem.id)).all())


@app.get("/items/{sku}", response_model=ItemResponse)
def get_item(sku: str, db: Session = Depends(get_db)) -> InventoryItem:
    item = db.scalar(select(InventoryItem).where(InventoryItem.sku == sku))
    if item is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Item not found")
    return item


@app.post("/items/{sku}/reserve", response_model=ItemResponse)
def reserve_stock(
    sku: str,
    payload: StockAdjustment,
    db: Session = Depends(get_db),
) -> InventoryItem:
    item = db.scalar(
        select(InventoryItem).where(InventoryItem.sku == sku).with_for_update()
    )
    if item is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Item not found")
    if item.quantity < payload.quantity:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Insufficient stock for SKU '{sku}': available={item.quantity}, requested={payload.quantity}",
        )
    item.quantity -= payload.quantity
    db.commit()
    db.refresh(item)
    return item


@app.post("/items/{sku}/release", response_model=ItemResponse)
def release_stock(
    sku: str,
    payload: StockAdjustment,
    db: Session = Depends(get_db),
) -> InventoryItem:
    item = db.scalar(
        select(InventoryItem).where(InventoryItem.sku == sku).with_for_update()
    )
    if item is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Item not found")
    item.quantity += payload.quantity
    db.commit()
    db.refresh(item)
    return item
