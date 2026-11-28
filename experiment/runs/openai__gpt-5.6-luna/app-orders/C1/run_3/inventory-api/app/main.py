import os
import time
from decimal import Decimal
from typing import Any

from fastapi import FastAPI, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import Integer, Numeric, String, create_engine, select
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column

app = FastAPI(title="Inventory API", version="1.0.0")


def database_url() -> str:
    return os.getenv(
        "DATABASE_URL",
        "postgresql+psycopg2://app:app@localhost:5432/appdb",
    )


engine = create_engine(database_url(), pool_pre_ping=True)


class Base(DeclarativeBase):
    pass


class InventoryItem(Base):
    __tablename__ = "inventory_items"

    sku: Mapped[str] = mapped_column(String(100), primary_key=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    unit_price: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)


class InventoryItemRequest(BaseModel):
    sku: str = Field(min_length=1, max_length=100)
    name: str = Field(min_length=1, max_length=255)
    quantity: int = Field(ge=0)
    unit_price: Decimal = Field(ge=0)


class InventoryRequestItem(BaseModel):
    sku: str = Field(min_length=1, max_length=100)
    quantity: int = Field(gt=0)


class ReservationRequest(BaseModel):
    items: list[InventoryRequestItem] = Field(min_length=1)


def initialize_database() -> None:
    for attempt in range(30):
        try:
            Base.metadata.create_all(engine)
            with Session(engine) as session:
                if session.get(InventoryItem, "SKU-1") is None:
                    session.add(
                        InventoryItem(
                            sku="SKU-1",
                            name="Example product",
                            quantity=100,
                            unit_price=Decimal("19.99"),
                        )
                    )
                    session.commit()
            return
        except Exception:
            if attempt == 29:
                raise
            time.sleep(2)


@app.on_event("startup")
def startup() -> None:
    initialize_database()


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/ready")
def ready() -> dict[str, str]:
    with Session(engine) as session:
        session.execute(select(InventoryItem).limit(1))
    return {"status": "ready"}


@app.post("/inventory/items", status_code=status.HTTP_201_CREATED)
def create_inventory_item(request: InventoryItemRequest) -> dict[str, Any]:
    with Session(engine) as session:
        if session.get(InventoryItem, request.sku):
            raise HTTPException(status_code=409, detail="SKU already exists")

        item = InventoryItem(**request.model_dump())
        session.add(item)
        session.commit()
        return request.model_dump()


@app.get("/inventory/items")
def list_inventory() -> list[dict[str, Any]]:
    with Session(engine) as session:
        items = session.scalars(select(InventoryItem)).all()
        return [
            {
                "sku": item.sku,
                "name": item.name,
                "quantity": item.quantity,
                "unit_price": item.unit_price,
            }
            for item in items
        ]


@app.post("/inventory/reserve")
def reserve_inventory(request: ReservationRequest) -> dict[str, Any]:
    with Session(engine) as session:
        reserved: list[dict[str, Any]] = []

        # Lock every requested row before checking or changing stock.
        for requested in request.items:
            item = session.execute(
                select(InventoryItem)
                .where(InventoryItem.sku == requested.sku)
                .with_for_update()
            ).scalar_one_or_none()

            if item is None:
                raise HTTPException(
                    status_code=409,
                    detail=f"Unknown SKU: {requested.sku}",
                )

            if item.quantity < requested.quantity:
                raise HTTPException(
                    status_code=409,
                    detail=f"Insufficient inventory for SKU: {requested.sku}",
                )

            item.quantity -= requested.quantity
            reserved.append(
                {
                    "sku": item.sku,
                    "quantity": requested.quantity,
                    "unit_price": item.unit_price,
                }
            )

        session.commit()
        return {"items": reserved}


@app.post("/inventory/release")
def release_inventory(request: ReservationRequest) -> dict[str, str]:
    with Session(engine) as session:
        for requested in request.items:
            item = session.execute(
                select(InventoryItem)
                .where(InventoryItem.sku == requested.sku)
                .with_for_update()
            ).scalar_one_or_none()

            if item is not None:
                item.quantity += requested.quantity

        session.commit()
        return {"status": "released"}
