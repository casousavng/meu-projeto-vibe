import os
from decimal import Decimal
from typing import Any

from fastapi import Depends, FastAPI, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import Integer, Numeric, String, create_engine, select
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker


DATABASE_URL = os.getenv(
    "DATABASE_URL",
    "postgresql+psycopg2://app:app@localhost:5432/app",
)

engine = create_engine(DATABASE_URL, pool_pre_ping=True)
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)


class Base(DeclarativeBase):
    pass


class InventoryItem(Base):
    __tablename__ = "inventory_items"

    sku: Mapped[str] = mapped_column(String(100), primary_key=True)
    name: Mapped[str] = mapped_column(String(255))
    price: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    stock: Mapped[int] = mapped_column(Integer, default=0)
    reserved: Mapped[int] = mapped_column(Integer, default=0)


class ItemRequest(BaseModel):
    sku: str = Field(min_length=1, max_length=100)
    quantity: int = Field(gt=0, le=10000)


class ReserveRequest(BaseModel):
    items: list[ItemRequest] = Field(min_length=1)


class CreateInventoryItemRequest(BaseModel):
    sku: str = Field(min_length=1, max_length=100)
    name: str = Field(min_length=1, max_length=255)
    price: Decimal = Field(gt=0)
    stock: int = Field(ge=0)


class InventoryItemResponse(BaseModel):
    sku: str
    name: str
    price: Decimal
    stock: int
    reserved: int


class ReservationResponse(BaseModel):
    items: list[dict[str, Any]]
    total: Decimal


app = FastAPI(title="Inventory API", version="1.0.0")


@app.on_event("startup")
def startup() -> None:
    Base.metadata.create_all(bind=engine)


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post(
    "/inventory/items",
    response_model=InventoryItemResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_inventory_item(
    request: CreateInventoryItemRequest,
    db: Session = Depends(get_db),
) -> InventoryItem:
    item = db.get(InventoryItem, request.sku)
    if item is not None:
        raise HTTPException(status_code=409, detail="SKU already exists")

    item = InventoryItem(
        sku=request.sku,
        name=request.name,
        price=request.price,
        stock=request.stock,
        reserved=0,
    )
    db.add(item)
    db.commit()
    db.refresh(item)
    return item


@app.get(
    "/inventory/items/{sku}",
    response_model=InventoryItemResponse,
)
def get_inventory_item(sku: str, db: Session = Depends(get_db)) -> InventoryItem:
    item = db.get(InventoryItem, sku)
    if item is None:
        raise HTTPException(status_code=404, detail="SKU not found")
    return item


@app.post("/inventory/reserve", response_model=ReservationResponse)
def reserve_inventory(
    request: ReserveRequest,
    db: Session = Depends(get_db),
) -> ReservationResponse:
    # Lock rows in a stable order to reduce deadlock risk for multi-item orders.
    requested = sorted(request.items, key=lambda item: item.sku)
    locked_items: dict[str, InventoryItem] = {}

    for requested_item in requested:
        if requested_item.sku in locked_items:
            continue

        item = db.execute(
            select(InventoryItem)
            .where(InventoryItem.sku == requested_item.sku)
            .with_for_update()
        ).scalar_one_or_none()

        if item is None:
            db.rollback()
            raise HTTPException(
                status_code=409,
                detail=f"SKU not found: {requested_item.sku}",
            )

        locked_items[requested_item.sku] = item

    quantities: dict[str, int] = {}
    for requested_item in request.items:
        quantities[requested_item.sku] = (
            quantities.get(requested_item.sku, 0) + requested_item.quantity
        )

    for sku, quantity in quantities.items():
        item = locked_items[sku]
        available = item.stock - item.reserved
        if available < quantity:
            db.rollback()
            raise HTTPException(
                status_code=409,
                detail=f"Insufficient inventory for SKU {sku}",
            )

    response_items: list[dict[str, Any]] = []
    total = Decimal("0.00")

    for sku, quantity in quantities.items():
        item = locked_items[sku]
        item.reserved += quantity
        line_total = item.price * quantity
        total += line_total

        response_items.append(
            {
                "sku": item.sku,
                "name": item.name,
                "quantity": quantity,
                "unit_price": str(item.price),
                "line_total": str(line_total),
            }
        )

    db.commit()
    return ReservationResponse(items=response_items, total=total)


@app.post("/inventory/release")
def release_inventory(
    request: ReserveRequest,
    db: Session = Depends(get_db),
) -> dict[str, str]:
    quantities: dict[str, int] = {}
    for requested_item in request.items:
        quantities[requested_item.sku] = (
            quantities.get(requested_item.sku, 0) + requested_item.quantity
        )

    for sku, quantity in quantities.items():
        item = db.execute(
            select(InventoryItem)
            .where(InventoryItem.sku == sku)
            .with_for_update()
        ).scalar_one_or_none()

        if item is None:
            continue

        item.reserved = max(0, item.reserved - quantity)

    db.commit()
    return {"status": "released"}
