import os
import time
import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

import httpx
from fastapi import FastAPI, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import DateTime, Integer, Numeric, String, create_engine, func
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column

app = FastAPI(title="Orders API", version="1.0.0")


def database_url() -> str:
    return os.getenv(
        "DATABASE_URL",
        "postgresql+psycopg2://app:app@localhost:5432/appdb",
    )


engine = create_engine(database_url(), pool_pre_ping=True)


class Base(DeclarativeBase):
    pass


class Order(Base):
    __tablename__ = "orders"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    total: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    items: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class OrderItem(BaseModel):
    sku: str = Field(min_length=1, max_length=100)
    quantity: int = Field(gt=0, le=10000)
    unit_price: Decimal | None = Field(default=None, ge=0)


class CreateOrderRequest(BaseModel):
    items: list[OrderItem] = Field(min_length=1)


class OrderResponse(BaseModel):
    id: uuid.UUID
    status: str
    total: Decimal
    items: list[dict[str, Any]]
    created_at: datetime


def initialize_database() -> None:
    for attempt in range(30):
        try:
            Base.metadata.create_all(engine)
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
        session.execute(func.now().select())
    return {"status": "ready"}


@app.post(
    "/orders",
    response_model=OrderResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_order(request: CreateOrderRequest) -> Order:
    inventory_url = os.getenv(
        "INVENTORY_API_URL",
        "http://localhost:8001",
    ).rstrip("/")

    reservation_items = [
        {"sku": item.sku, "quantity": item.quantity}
        for item in request.items
    ]

    try:
        with httpx.Client(timeout=5.0) as client:
            response = client.post(
                f"{inventory_url}/inventory/reserve",
                json={"items": reservation_items},
            )
    except httpx.HTTPError as exc:
        raise HTTPException(
            status_code=503,
            detail="Inventory service is unavailable",
        ) from exc

    if response.status_code == 409:
        raise HTTPException(status_code=409, detail=response.json().get("detail"))
    if response.status_code >= 400:
        raise HTTPException(
            status_code=502,
            detail="Inventory service rejected the reservation",
        )

    reservation = response.json()
    reserved_items = reservation["items"]
    total = sum(
        Decimal(str(item["unit_price"])) * int(item["quantity"])
        for item in reserved_items
    )

    order = Order(
        id=uuid.uuid4(),
        status="confirmed",
        total=total,
        items=reserved_items,
    )

    try:
        with Session(engine) as session:
            session.add(order)
            session.commit()
            session.refresh(order)
            return order
    except Exception as exc:
        # Compensate for a reservation if order persistence fails.
        try:
            with httpx.Client(timeout=5.0) as client:
                client.post(
                    f"{inventory_url}/inventory/release",
                    json={"items": reservation_items},
                )
        finally:
            raise HTTPException(
                status_code=500,
                detail="Order could not be persisted",
            ) from exc


@app.get("/orders/{order_id}", response_model=OrderResponse)
def get_order(order_id: uuid.UUID) -> Order:
    with Session(engine) as session:
        order = session.get(Order, order_id)
        if not order:
            raise HTTPException(status_code=404, detail="Order not found")
        return order
