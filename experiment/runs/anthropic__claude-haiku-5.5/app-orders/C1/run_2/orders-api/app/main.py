import logging
import os
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from .database import Base, engine, get_db
from .inventory_client import (
    InventoryClient,
    InventoryError,
    InventoryRejected,
    InventoryUnavailable,
    InsufficientStock,
)
from .models import Order, OrderItem, OrderStatus
from .schemas import OrderCreate, OrderOut

logger = logging.getLogger("orders-api")


@asynccontextmanager
async def lifespan(app: FastAPI):
    Base.metadata.create_all(bind=engine)
    app.state.inventory = InventoryClient(
        base_url=os.environ["INVENTORY_API_URL"],
        timeout_seconds=float(os.getenv("INVENTORY_TIMEOUT_SECONDS", "3")),
    )
    try:
        yield
    finally:
        app.state.inventory.close()


app = FastAPI(title="orders-api", version="1.0.0", lifespan=lifespan)


def get_inventory(request: Request) -> InventoryClient:
    return request.app.state.inventory


def _transition(db: Session, order: Order, new_status: str) -> None:
    order.status = new_status
    db.commit()


def _release_quietly(inventory: InventoryClient, order_id: str) -> None:
    try:
        inventory.release(order_id)
    except InventoryError:
        logger.exception(
            "failed to release reservation %s; manual reconciliation may be required",
            order_id,
        )


# ---------- health ----------

@app.get("/healthz")
def healthz() -> dict:
    return {"status": "ok"}


@app.get("/readyz")
def readyz(db: Session = Depends(get_db)) -> dict:
    try:
        db.execute(text("SELECT 1"))
    except Exception as exc:
        raise HTTPException(status_code=503, detail="database unavailable") from exc
    return {"status": "ready"}


# ---------- orders ----------

@app.post(
    "/orders",
    response_model=OrderOut,
    status_code=201,
    responses={
        409: {"description": "Insufficient stock"},
        422: {"description": "Inventory rejected the request"},
        502: {"description": "Inventory service unavailable"},
    },
)
def create_order(
    body: OrderCreate,
    db: Session = Depends(get_db),
    inventory: InventoryClient = Depends(get_inventory),
):
    # 1. Persist the order as PENDING first so it exists before we touch inventory.
    order = Order(
        customer_id=body.customer_id,
        status=OrderStatus.PENDING,
        items=[OrderItem(sku=i.sku, quantity=i.quantity) for i in body.items],
    )
    db.add(order)
    db.commit()
    db.refresh(order)

    # 2. Reserve stock in inventory-api. The order id doubles as the
    #    idempotency key, so retries are safe.
    line_payload = [{"sku": i.sku, "quantity": i.quantity} for i in body.items]
    try:
        inventory.reserve(order.id, line_payload)
    except InsufficientStock as exc:
        _transition(db, order, OrderStatus.REJECTED)
        raise HTTPException(
            status_code=409,
            detail={"message": "insufficient stock", "order_id": order.id, "inventory": exc.detail},
        )
    except InventoryRejected as exc:
        _transition(db, order, OrderStatus.REJECTED)
        raise HTTPException(
            status_code=422,
            detail={"message": "inventory rejected request", "order_id": order.id, "inventory": exc.detail},
        )
    except InventoryUnavailable:
        # The reservation may or may not have been applied (e.g. timeout after commit),
        # so attempt a best-effort release to avoid leaking stock.
        _transition(db, order, OrderStatus.FAILED)
        _release_quietly(inventory, order.id)
        raise HTTPException(
            status_code=502,
            detail={"message": "inventory service unavailable", "order_id": order.id},
        )

    # 3. Stock is reserved; mark the order CONFIRMED. If this fails, compensate.
    try:
        _transition(db, order, OrderStatus.CONFIRMED)
    except Exception:
        db.rollback()
        _release_quietly(inventory, order.id)
        raise

    return order


@app.get("/orders/{order_id}", response_model=OrderOut)
def get_order(order_id: str, db: Session = Depends(get_db)):
    order = db.get(Order, order_id)
    if order is None:
        raise HTTPException(status_code=404, detail="order not found")
    return order


@app.get("/orders", response_model=list[OrderOut])
def list_orders(
    customer_id: str | None = None,
    limit: int = Query(50, ge=1, le=200),
    db: Session = Depends(get_db),
):
    stmt = select(Order).order_by(Order.created_at.desc()).limit(limit)
    if customer_id:
        stmt = stmt.where(Order.customer_id == customer_id)
    return db.scalars(stmt).all()


@app.post(
    "/orders/{order_id}/cancel",
    response_model=OrderOut,
    responses={
        404: {"description": "Order not found"},
        409: {"description": "Order is not in a cancellable state"},
        502: {"description": "Inventory service unavailable"},
    },
)
def cancel_order(
    order_id: str,
    db: Session = Depends(get_db),
    inventory: InventoryClient = Depends(get_inventory),
):
    order = db.get(Order, order_id)
    if order is None:
        raise HTTPException(status_code=404, detail="order not found")
    if order.status == OrderStatus.CANCELLED:
        return order
    if order.status != OrderStatus.CONFIRMED:
        raise HTTPException(
            status_code=409,
            detail=f"cannot cancel order in status {order.status}",
        )

    try:
        inventory.release(order.id)
    except InventoryError as exc:
        raise HTTPException(status_code=502, detail="inventory service unavailable") from exc

    _transition(db, order, OrderStatus.CANCELLED)
    return order
