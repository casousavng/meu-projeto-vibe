from fastapi import Depends, FastAPI, HTTPException, status
from sqlalchemy.orm import Session

from . import models
from .db import Base, engine, get_db
from .schemas import (
    InventoryItemCreate,
    InventoryItemResponse,
    ReservationRequest,
)


app = FastAPI(title="Inventory API", version="1.0.0")


@app.on_event("startup")
def create_tables() -> None:
    Base.metadata.create_all(bind=engine)


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok", "service": "inventory-api"}


@app.post(
    "/items",
    response_model=InventoryItemResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_item(
    payload: InventoryItemCreate,
    db: Session = Depends(get_db),
) -> models.InventoryItem:
    if db.get(models.InventoryItem, payload.sku):
        raise HTTPException(status_code=409, detail="SKU already exists")

    item = models.InventoryItem(**payload.model_dump())
    db.add(item)
    db.commit()
    db.refresh(item)
    return item


@app.get("/items/{sku}", response_model=InventoryItemResponse)
def get_item(sku: str, db: Session = Depends(get_db)) -> models.InventoryItem:
    item = db.get(models.InventoryItem, sku)
    if item is None:
        raise HTTPException(status_code=404, detail="SKU not found")
    return item


@app.post("/reserve", response_model=InventoryItemResponse)
def reserve_inventory(
    payload: ReservationRequest,
    db: Session = Depends(get_db),
) -> models.InventoryItem:
    item = (
        db.query(models.InventoryItem)
        .filter(models.InventoryItem.sku == payload.sku)
        .with_for_update()
        .first()
    )

    if item is None:
        raise HTTPException(status_code=404, detail="SKU not found")

    if item.available_quantity < payload.quantity:
        raise HTTPException(status_code=409, detail="Insufficient inventory")

    item.available_quantity -= payload.quantity
    db.commit()
    db.refresh(item)
    return item
