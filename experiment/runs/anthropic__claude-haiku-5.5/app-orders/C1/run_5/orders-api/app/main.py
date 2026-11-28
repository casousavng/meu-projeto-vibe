import logging
import uuid
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, HTTPException, Query
from sqlalchemy import select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from . import models, schemas
from .config import settings
from .database import Base, get_db, init_db
from .inventory_client import InsufficientStock, InventoryClient, InventoryUnavailable

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("orders-api")

inventory = InventoryClient(settings.inventory_base_url, settings.inventory_timeout_seconds)


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db(Base)
    yield
    inventory.close()


app = FastAPI(title="orders-api", version="1.0.0", lifespan=lifespan)


def _set_status(db: Session, order: models.Order, status: str) -> None:
    order.status = status
    db.commit()
    db.refresh(order)


@app.get("/livez")
def livez():
    return {"status": "alive"}


@app.get("/health")
def health(db: Session = Depends(get_db)):
    db.execute(text("SELECT 1"))
    return {"status": "ok"}


@app.post(
    "/orders",
    response_model=schemas.OrderOut,
    status_code=201,
    responses={
        409: {"description": "Insufficient stock"},
        503: {"description": "Inventory service unavailable"},
    },
)
def create_order(payload: schemas.OrderCreate, db: Session = Depends(get_db)):
    # 1. Persist the order first so a crash leaves a visible PENDING record.
    order = models.Order(
        customer_id=payload.customer_id,
        status=models.STATUS_PENDING,
        items=[models.OrderItem(sku=i.sku, quantity=i.quantity) for i in payload.items],
    )
    db.add(order)
    db.commit()
    db.refresh(order)

    # 2. Reserve stock in inventory-api, using the order id as the reservation id.
    lines = [{"sku": i.sku, "quantity": i.quantity} for i in payload.items]
    try:
        inventory.reserve(order.id, lines)
    except InsufficientStock as exc:
        _set_status(db, order, models.STATUS_REJECTED)
        raise HTTPException(status_code=409, detail=exc.detail)
    except InventoryUnavailable as exc:
        log.warning("inventory unavailable for order %s: %s", order.id, exc)
        inventory.release_quietly(order.id)  # the reserve may have landed despite the error
        _set_status(db, order, models.STATUS_FAILED)
        raise HTTPException(status_code=503, detail="inventory service unavailable")

    # 3. Confirm. If this fails, undo the reservation.
    try:
        _set_status(db, order, models.STATUS_CONFIRMED)
    except SQLAlchemyError:
        db.rollback()
        log.exception("failed to confirm order %s; releasing stock", order.id)
        inventory.release_quietly(order.id)
        raise HTTPException(status_code=500, detail="failed to confirm order")

    return order


@app.get("/orders/{order_id}", response_model=schemas.OrderOut)
def get_order(order_id: uuid.UUID, db: Session = Depends(get_db)):
    order = db.get(models.Order, order_id)
    if order is None:
        raise HTTPException(status_code=404, detail="order not found")
    return order


@app.get("/orders", response_model=list[schemas.OrderOut])
def list_orders(
    customer_id: str | None = None,
    limit: int = Query(50, ge=1, le=200),
    db: Session = Depends(get_db),
):
    stmt = select(models.Order).order_by(models.Order.created_at.desc()).limit(limit)
    if customer_id:
        stmt = stmt.where(models.Order.customer_id == customer_id)
    return db.scalars(stmt).all()
