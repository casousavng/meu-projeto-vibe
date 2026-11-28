import logging
import uuid
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app import models, schemas
from app.config import settings
from app.database import Base, engine, get_db
from app.inventory_client import InventoryClient, InventoryRejected, InventoryUnavailable

logger = logging.getLogger("orders-api")
logging.basicConfig(level=logging.INFO)

inventory = InventoryClient(
    base_url=settings.inventory_base_url,
    timeout=settings.inventory_timeout_seconds,
)


@asynccontextmanager
async def lifespan(_: FastAPI):
    # For production, replace with Alembic migrations.
    Base.metadata.create_all(bind=engine)
    yield
    inventory.close()


app = FastAPI(title="orders-api", version="1.0.0", lifespan=lifespan)


def _release_quietly(order_id: str) -> None:
    """Best-effort compensation. Production systems should back this with an outbox or reconciliation job."""
    try:
        inventory.release(order_id)
    except (InventoryUnavailable, InventoryRejected):
        logger.error(
            "compensation failed for order %s; reservation may need manual reconciliation",
            order_id,
        )


# ---------- Health ----------

@app.get("/healthz")
def liveness():
    return {"status": "ok"}


@app.get("/readyz")
def readiness(db: Session = Depends(get_db)):
    # Readiness checks only the local DB. Checking inventory here would cause cascading failures.
    try:
        db.execute(select(1))
    except SQLAlchemyError as exc:
        raise HTTPException(status_code=503, detail="database unavailable") from exc
    return {"status": "ready"}


# ---------- Orders ----------

@app.post("/orders", response_model=schemas.OrderOut, status_code=201)
def create_order(body: schemas.OrderIn, db: Session = Depends(get_db)):
    order_id = str(uuid.uuid4())
    lines = [{"sku": item.sku, "quantity": item.quantity} for item in body.items]

    # Step 1: reserve stock in inventory-api. The order_id is the idempotency key.
    try:
        inventory.reserve(order_id, lines)
    except InventoryRejected as exc:
        status = 409 if exc.status_code == 409 else 422
        raise HTTPException(
            status_code=status,
            detail={"reason": "inventory_rejected", "inventory": exc.detail},
        )
    except InventoryUnavailable:
        raise HTTPException(status_code=503, detail="inventory service unavailable")

    # Step 2: persist the order locally. On failure, compensate by releasing stock.
    try:
        order = models.Order(
            id=order_id,
            customer_id=body.customer_id,
            status="CONFIRMED",
            items=[
                models.OrderItem(sku=item.sku, quantity=item.quantity)
                for item in body.items
            ],
        )
        db.add(order)
        db.commit()
        db.refresh(order)
    except SQLAlchemyError:
        db.rollback()
        logger.exception("failed to persist order %s; releasing reservation", order_id)
        _release_quietly(order_id)
        raise HTTPException(status_code=500, detail="failed to persist order")

    return order


@app.get("/orders/{order_id}", response_model=schemas.OrderOut)
def get_order(order_id: str, db: Session = Depends(get_db)):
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


@app.post("/orders/{order_id}/cancel", response_model=schemas.OrderOut)
def cancel_order(order_id: str, db: Session = Depends(get_db)):
    order = db.get(models.Order, order_id)
    if order is None:
        raise HTTPException(status_code=404, detail="order not found")
    if order.status == "CANCELLED":
        return order
    if order.status != "CONFIRMED":
        raise HTTPException(status_code=409, detail=f"order is {order.status}")

    try:
        inventory.release(order_id)
    except InventoryUnavailable:
        raise HTTPException(status_code=503, detail="inventory service unavailable")
    except InventoryRejected as exc:
        raise HTTPException(
            status_code=409,
            detail={"reason": "inventory_rejected", "inventory": exc.detail},
        )

    order.status = "CANCELLED"
    db.commit()
    db.refresh(order)
    return order
