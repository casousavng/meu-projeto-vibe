import logging
import time
from collections import Counter
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, HTTPException, Request
from sqlalchemy import text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from .config import settings
from .db import Base, engine, get_db
from .inventory_client import (
    InsufficientStock,
    InventoryClient,
    InventoryRejected,
    InventoryUnavailable,
)
from .models import Order, OrderItem
from .schemas import OrderIn, OrderOut

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("orders-api")

PENDING = "PENDING"
CONFIRMED = "CONFIRMED"
REJECTED = "REJECTED"
FAILED = "FAILED"
CANCELLED = "CANCELLED"


def init_db(retries: int = 30, delay_seconds: float = 2.0) -> None:
    for attempt in range(1, retries + 1):
        try:
            Base.metadata.create_all(bind=engine)
            return
        except OperationalError as exc:
            log.warning("database not ready (attempt %d/%d): %s", attempt, retries, exc.orig)
            time.sleep(delay_seconds)
    raise RuntimeError("database unavailable after retries")


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    client = InventoryClient(settings.inventory_base_url, settings.inventory_timeout_seconds)
    app.state.inventory = client
    try:
        yield
    finally:
        client.close()


app = FastAPI(title="orders-api", version="1.0.0", lifespan=lifespan)


def get_inventory(request: Request) -> InventoryClient:
    return request.app.state.inventory


def _load_order(db: Session, order_id: str) -> Order:
    order = db.get(Order, order_id)
    if order is None:
        raise HTTPException(status_code=404, detail="Order not found")
    return order


@app.get("/healthz")
def healthz():
    return {"status": "ok"}


@app.get("/readyz")
def readyz(db: Session = Depends(get_db)):
    db.execute(text("SELECT 1"))
    return {"status": "ready"}


@app.post(
    "/orders",
    response_model=OrderOut,
    status_code=201,
    responses={
        409: {"description": "Insufficient stock; order persisted as REJECTED"},
        422: {"description": "Unknown SKU; order persisted as REJECTED"},
        503: {"description": "inventory-api unavailable; order persisted as FAILED"},
    },
)
def create_order(
    body: OrderIn,
    db: Session = Depends(get_db),
    inventory: InventoryClient = Depends(get_inventory),
):
    # Merge duplicate SKUs so inventory and the order agree on quantities.
    quantities: Counter[str] = Counter()
    for line in body.items:
        quantities[line.sku] += line.quantity

    order = Order(customer_id=body.customer_id, status=PENDING, total_cents=0)
    order.items = [
        OrderItem(sku=sku, quantity=qty, unit_price_cents=0)
        for sku, qty in sorted(quantities.items())
    ]
    db.add(order)
    db.commit()  # persist the PENDING order before calling downstream
    order_id = order.id

    try:
        reservation = inventory.reserve(
            order_id,
            [{"sku": sku, "quantity": qty} for sku, qty in sorted(quantities.items())],
        )
    except InsufficientStock as exc:
        order.status = REJECTED
        order.failure_reason = exc.detail
        db.commit()
        raise HTTPException(
            status_code=409,
            detail={"order_id": order_id, "status": REJECTED, "reason": exc.detail},
        )
    except InventoryRejected as exc:
        order.status = REJECTED
        order.failure_reason = exc.detail
        db.commit()
        raise HTTPException(
            status_code=422,
            detail={"order_id": order_id, "status": REJECTED, "reason": exc.detail},
        )
    except InventoryUnavailable as exc:
        order.status = FAILED
        order.failure_reason = str(exc)
        db.commit()
        log.error("order %s failed: %s", order_id, exc)
        raise HTTPException(
            status_code=503,
            detail={
                "order_id": order_id,
                "status": FAILED,
                "reason": "inventory service unavailable; retry or cancel",
            },
        )

    prices = {line["sku"]: int(line["unit_price_cents"]) for line in reservation["lines"]}
    for item in order.items:
        item.unit_price_cents = prices[item.sku]
    order.total_cents = sum(i.unit_price_cents * i.quantity for i in order.items)
    order.status = CONFIRMED
    db.commit()
    db.refresh(order)
    return order


@app.get("/orders/{order_id}", response_model=OrderOut)
def get_order(order_id: str, db: Session = Depends(get_db)):
    return _load_order(db, order_id)


@app.post("/orders/{order_id}/cancel", response_model=OrderOut)
def cancel_order(
    order_id: str,
    db: Session = Depends(get_db),
    inventory: InventoryClient = Depends(get_inventory),
):
    order = _load_order(db, order_id)
    if order.status == CANCELLED:
        return order
    if order.status not in (CONFIRMED, FAILED):
        raise HTTPException(
            status_code=409,
            detail=f"Order in status {order.status} cannot be cancelled",
        )

    try:
        inventory.release(order.id)
    except InventoryUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc))

    order.status = CANCELLED
    db.commit()
    return order
