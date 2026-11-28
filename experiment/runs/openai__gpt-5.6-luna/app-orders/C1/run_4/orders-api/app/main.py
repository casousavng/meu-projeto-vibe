import os

import httpx
from fastapi import Depends, FastAPI, HTTPException, status
from sqlalchemy.orm import Session

from . import models
from .db import Base, engine, get_db
from .schemas import OrderCreate, OrderResponse


app = FastAPI(title="Orders API", version="1.0.0")
INVENTORY_API_URL = os.getenv("INVENTORY_API_URL", "http://localhost:8001")


@app.on_event("startup")
def create_tables() -> None:
    Base.metadata.create_all(bind=engine)


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok", "service": "orders-api"}


@app.post(
    "/orders",
    response_model=OrderResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_order(
    payload: OrderCreate,
    db: Session = Depends(get_db),
) -> models.Order:
    try:
        response = httpx.post(
            f"{INVENTORY_API_URL.rstrip('/')}/reserve",
            json={"sku": payload.sku, "quantity": payload.quantity},
            timeout=5.0,
        )
    except httpx.RequestError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Inventory service is unavailable",
        ) from exc

    if response.status_code == 404:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="SKU not found",
        )

    if response.status_code == 409:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Insufficient inventory",
        )

    if response.status_code >= 400:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Inventory service rejected the reservation",
        )

    inventory_item = response.json()
    unit_price = inventory_item["unit_price"]
    total_price = unit_price * payload.quantity

    order = models.Order(
        sku=payload.sku,
        quantity=payload.quantity,
        unit_price=unit_price,
        total_price=total_price,
        status="confirmed",
    )
    db.add(order)
    db.commit()
    db.refresh(order)
    return order


@app.get("/orders/{order_id}", response_model=OrderResponse)
def get_order(order_id: int, db: Session = Depends(get_db)) -> models.Order:
    order = db.get(models.Order, order_id)
    if order is None:
        raise HTTPException(status_code=404, detail="Order not found")
    return order
