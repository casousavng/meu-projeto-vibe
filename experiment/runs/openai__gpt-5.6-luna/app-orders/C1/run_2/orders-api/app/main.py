import os
from datetime import datetime
from decimal import Decimal
from typing import Any

import httpx
from fastapi import Depends, FastAPI, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import DateTime, Integer, JSON, Numeric, String, create_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker


DATABASE_URL = os.getenv(
    "DATABASE_URL",
    "postgresql+psycopg2://app:app@localhost:5432/app",
)
INVENTORY_API_URL = os.getenv(
    "INVENTORY_API_URL",
    "http://localhost:8001",
).rstrip("/")

engine = create_engine(DATABASE_URL, pool_pre_ping=True)
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)


class Base(DeclarativeBase):
    pass


class Order(Base):
    __tablename__ = "orders"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    status: Mapped[str] = mapped_column(String(32), default="confirmed")
    total: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    items: Mapped[list[dict[str, Any]]] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, default=datetime.utcnow, nullable=False
    )


class OrderItem(BaseModel):
    sku: str = Field(min_length=1, max_length=100)
    quantity: int = Field(gt=0, le=10000)


class CreateOrderRequest(BaseModel):
    items: list[OrderItem] = Field(min_length=1)


class OrderResponse(BaseModel):
    id: int
    status: str
    total: Decimal
    items: list[dict[str, Any]]
    created_at: datetime


app = FastAPI(title="Orders API", version="1.0.0")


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
    "/orders",
    response_model=OrderResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_order(
    request: CreateOrderRequest,
    db: Session = Depends(get_db),
) -> Order:
    payload = {"items": [item.model_dump() for item in request.items]}

    try:
        with httpx.Client(timeout=10.0) as client:
            reservation_response = client.post(
                f"{INVENTORY_API_URL}/inventory/reserve",
                json=payload,
            )
    except httpx.HTTPError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Inventory service is unavailable",
        ) from exc

    if reservation_response.status_code != 200:
        try:
            detail = reservation_response.json().get(
                "detail", "Unable to reserve inventory"
            )
        except ValueError:
            detail = "Unable to reserve inventory"

        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=detail,
        )

    reservation = reservation_response.json()
    order_items = reservation["items"]
    total = Decimal(str(reservation["total"]))

    order = Order(
        status="confirmed",
        total=total,
        items=order_items,
    )

    try:
        db.add(order)
        db.commit()
        db.refresh(order)
    except Exception:
        db.rollback()

        # Best-effort compensation if order persistence fails.
        try:
            with httpx.Client(timeout=10.0) as client:
                client.post(
                    f"{INVENTORY_API_URL}/inventory/release",
                    json={"items": payload["items"]},
                )
        finally:
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Order could not be persisted",
            )

    return order


@app.get("/orders/{order_id}", response_model=OrderResponse)
def get_order(order_id: int, db: Session = Depends(get_db)) -> Order:
    order = db.get(Order, order_id)
    if order is None:
        raise HTTPException(status_code=404, detail="Order not found")
    return order
