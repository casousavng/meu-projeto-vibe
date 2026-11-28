"""orders-api: accept orders, reserve stock over HTTP, persist to PostgreSQL."""

import logging
import secrets
from contextlib import asynccontextmanager
from decimal import Decimal

from fastapi import Depends, FastAPI, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from . import inventory_client, schemas
from .db import Base, engine, get_db
from .models import Order, OrderItem

logger = logging.getLogger("orders-api")

STATUS_CREATED = "CREATED"
STATUS_CANCELLED = "CANCELLED"


@asynccontextmanager
async def lifespan(_: FastAPI):
    # Demo convenience; use Alembic in production.
    Base.metadata.create_all(bind=engine)
    yield


app = FastAPI(title="orders-api", version="1.0.0", lifespan=lifespan)


# ----------------------------------------------------------------------- helpers
def _new_order_number() -> str:
    return f"ORD-{secrets.token_hex(6).upper()}"


def _release_all(reserved: list[tuple[str, int]]) -> None:
    """Best-effort compensation: never mask the original error."""
    for sku, quantity in reversed(reserved):
        try:
            inventory_client.release(sku, quantity)
        except inventory_client.InventoryError as exc:
            logger.error("failed to release %s x%d: %s", sku, quantity, exc)


def _load_order(db: Session, order_id: int) -> Order:
    order = db.scalar(
        select(Order).where(Order.id == order_id).options(selectinload(Order.items))
    )
    if order is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"Order {order_id} not found")
    return order


# --------------------------------------------------------------------------- ops
@app.get("/healthz", tags=["ops"])
def healthz() -> dict[str, str]:
    """Liveness: process is up (no dependencies checked)."""
    return {"status": "ok"}


@app.get("/readyz", tags=["ops"])
def readyz(db: Session = Depends(get_db)) -> dict[str, str]:
    """Readiness: database reachable *and* inventory-api reachable."""
    db.execute(select(1))
    try:
        inventory_client.health()
    except inventory_client.InventoryError as exc:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, f"inventory-api not ready: {exc}"
        ) from exc
    return {"status": "ready"}


# ------------------------------------------------------------------------ orders
@app.post(
    "/orders",
    response_model=schemas.OrderOut,
    status_code=status.HTTP_201_CREATED,
    tags=["orders"],
)
def create_order(payload: schemas.OrderCreate, db: Session = Depends(get_db)) -> Order:
    reserved: list[tuple[str, int]] = []
    priced: list[tuple[str, int, Decimal]] = []

    # 1) Reserve every line item. Any failure rolls back what we already took.
    try:
        for item in payload.items:
            product = inventory_client.reserve(item.sku, item.quantity)
            reserved.append((item.sku, item.quantity))
            priced.append((item.sku, item.quantity, Decimal(str(product["price"]))))
    except inventory_client.ProductNotFound as exc:
        _release_all(reserved)
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc
    except inventory_client.InsufficientStock as exc:
        _release_all(reserved)
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    except inventory_client.InventoryError as exc:
        _release_all(reserved)
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, str(exc)) from exc

    total = sum((qty * price for _, qty, price in priced), Decimal("0.00"))

    # 2) Persist. If the commit fails, give the stock back.
    try:
        order = Order(
            order_number=_new_order_number(),
            customer_id=payload.customer_id,
            status=STATUS_CREATED,
            total=total,
        )
        order.items = [
            OrderItem(sku=sku, quantity=qty, unit_price=price)
            for sku, qty, price in priced
        ]
        db.add(order)
        db.commit()
    except Exception:
        db.rollback()
        logger.exception("failed to persist order; releasing reserved stock")
        _release_all(reserved)
        raise HTTPException(
            status.HTTP_500_INTERNAL_SERVER_ERROR, "failed to persist order"
        )

    logger.info("created order %s for %s", order.order_number, payload.customer_id)
    return _load_order(db, order.id)


@app.get("/orders", response_model=list[schemas.OrderOut], tags=["orders"])
def list_orders(
    customer_id: str | None = None,
    limit: int = Query(50, ge=1, le=200),
    db: Session = Depends(get_db),
) -> list[Order]:
    stmt = select(Order).options(selectinload(Order.items))
    if customer_id:
        stmt = stmt.where(Order.customer_id == customer_id)
    stmt = stmt.order_by(Order.id.desc()).limit(limit)
    return list(db.scalars(stmt))


@app.get("/orders/{order_id}", response_model=schemas.OrderOut, tags=["orders"])
def get_order(order_id: int, db: Session = Depends(get_db)) -> Order:
    return _load_order(db, order_id)


@app.post("/orders/{order_id}/cancel", response_model=schemas.CancelOut, tags=["orders"])
def cancel_order(order_id: int, db: Session = Depends(get_db)) -> schemas.CancelOut:
    order = _load_order(db, order_id)
    if order.status != STATUS_CREATED:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            f"Order {order.order_number} is {order.status} and cannot be cancelled",
        )

    # Release stock first; only flip the status once inventory confirms.
    try:
        for item in order.items:
            inventory_client.release(item.sku, item.quantity)
    except inventory_client.InventoryError as exc:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, f"could not release stock: {exc}"
        ) from exc

    order.status = STATUS_CANCELLED
    db.commit()
    logger.info("cancelled order %s", order.order_number)

    return schemas.CancelOut(
        order_number=order.order_number,
        status=order.status,
        released=[schemas.OrderItemOut.model_validate(i) for i in order.items],
    )
