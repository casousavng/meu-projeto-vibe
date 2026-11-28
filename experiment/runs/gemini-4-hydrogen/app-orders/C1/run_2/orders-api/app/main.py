from contextlib import asynccontextmanager
import httpx
from fastapi import Depends, FastAPI, HTTPException, status
from sqlalchemy import select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.db import Base, engine, get_db, settings
from app.models import Order
from app.schemas import OrderCreate, OrderResponse


@asynccontextmanager
async def lifespan(_: FastAPI):
    Base.metadata.create_all(bind=engine)
    yield


app = FastAPI(title="Orders API", version="1.0.0", lifespan=lifespan)


@app.get("/health")
def health(db: Session = Depends(get_db)) -> dict[str, str]:
    db.execute(text("SELECT 1"))
    return {"status": "ok"}


@app.post("/orders", response_model=OrderResponse, status_code=status.HTTP_201_CREATED)
def create_order(payload: OrderCreate, db: Session = Depends(get_db)) -> Order:
    reserve_url = f"{settings.inventory_service_url.rstrip('/')}/items/{payload.sku}/reserve"
    release_url = f"{settings.inventory_service_url.rstrip('/')}/items/{payload.sku}/release"

    try:
        with httpx.Client(timeout=settings.inventory_timeout_seconds) as client:
            resp = client.post(reserve_url, json={"quantity": payload.quantity})
    except httpx.RequestError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"Inventory service unreachable: {exc}",
        )

    if resp.status_code == status.HTTP_404_NOT_FOUND:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"SKU '{payload.sku}' not found in inventory",
        )
    if resp.status_code == status.HTTP_409_CONFLICT:
        detail = resp.json().get("detail", "Insufficient inventory")
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=detail)
    if resp.status_code >= 400:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Inventory service returned error ({resp.status_code})",
        )

    order = Order(sku=payload.sku, quantity=payload.quantity, status="CONFIRMED")
    db.add(order)
    try:
        db.commit()
    except SQLAlchemyError as exc:
        db.rollback()
        try:
            with httpx.Client(timeout=settings.inventory_timeout_seconds) as client:
                client.post(release_url, json={"quantity": payload.quantity})
        except httpx.RequestError:
            pass
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to persist order: {exc}",
        )

    db.refresh(order)
    return order


@app.get("/orders", response_model=list[OrderResponse])
def list_orders(db: Session = Depends(get_db)) -> list[Order]:
    return list(db.scalars(select(Order).order_by(Order.id)).all())


@app.get("/orders/{order_id}", response_model=OrderResponse)
def get_order(order_id: int, db: Session = Depends(get_db)) -> Order:
    order = db.scalar(select(Order).where(Order.id == order_id))
    if order is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Order not found")
    return order
