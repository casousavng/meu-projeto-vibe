import os

import httpx
from fastapi import Depends, FastAPI, HTTPException, status
from sqlalchemy.orm import Session

from .database import Base, engine, get_db
from .models import Order
from .schemas import OrderCreate, OrderResponse


INVENTORY_URL = os.getenv("INVENTORY_URL", "http://localhost:8001")

app = FastAPI(title="Orders API", version="1.0.0")


@app.on_event("startup")
def create_tables() -> None:
    Base.metadata.create_all(bind=engine)


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post(
    "/orders",
    response_model=OrderResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_order(
    payload: OrderCreate,
    db: Session = Depends(get_db),
) -> Order:
    inventory_payload = {
        "items": [
            {"sku": item.sku, "quantity": item.quantity}
            for item in payload.items
        ]
    }

    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            response = await client.post(
                f"{INVENTORY_URL}/inventory/reserve",
                json=inventory_payload,
            )
    except httpx.RequestError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Inventory service is unavailable",
        ) from exc

    if response.status_code != httpx.codes.OK:
        try:
            detail = response.json().get("detail", "Inventory reservation failed")
        except ValueError:
            detail = "Inventory reservation failed"

        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=detail,
        )

    order = Order(
        customer_email=str(payload.customer_email),
        status="confirmed",
        items=[item.model_dump() for item in payload.items],
    )
    db.add(order)
    db.commit()
    db.refresh(order)

    return order


@app.get("/orders/{order_id}", response_model=OrderResponse)
def get_order(order_id: int, db: Session = Depends(get_db)) -> Order:
    order = db.get(Order, order_id)
    if order is None:
        raise HTTPException(status_code=404, detail="Order not found")
    return order
