import logging
import uuid

from sqlalchemy.orm import Session

from app.inventory_client import (
    InventoryClient,
    InventoryError,
    InsufficientStock,
    UnknownSku,
)
from app.models import LineStatus, Order, OrderItem, OrderStatus
from app.schemas import OrderCreate

logger = logging.getLogger("orders-api.service")


def reservation_id_for(order_id: uuid.UUID, sku: str) -> str:
    # Deterministic, so retries and compensations target the same reservation.
    return f"{order_id}:{sku}"


def _compensate(inventory: InventoryClient, order: Order, attempted: int) -> None:
    """Release every reservation that may have been created for this order."""
    for index, line in enumerate(order.items):
        if index >= attempted:
            line.line_status = LineStatus.SKIPPED
            continue
        try:
            inventory.release(reservation_id_for(order.id, line.sku))
            line.line_status = LineStatus.RELEASED
        except InventoryError:
            logger.exception("compensation failed order=%s sku=%s", order.id, line.sku)
            line.line_status = LineStatus.RELEASE_FAILED


def place_order(db: Session, inventory: InventoryClient, payload: OrderCreate) -> Order:
    # Step 1: persist the order as PENDING so there is a durable record even if we crash mid-flow.
    order = Order(
        status=OrderStatus.PENDING,
        items=[
            OrderItem(sku=line.sku, quantity=line.quantity, line_status=LineStatus.PENDING)
            for line in payload.items
        ],
    )
    db.add(order)
    db.commit()

    # Step 2: reserve stock line by line.
    attempted = 0
    try:
        for line in order.items:
            attempted += 1
            inventory.reserve(reservation_id_for(order.id, line.sku), line.sku, line.quantity)
            line.line_status = LineStatus.RESERVED
        order.status = OrderStatus.CONFIRMED

    except (InsufficientStock, UnknownSku) as exc:
        order.status = OrderStatus.REJECTED
        order.failure_reason = str(exc)
        _compensate(inventory, order, attempted)

    except InventoryError as exc:
        order.status = OrderStatus.FAILED
        order.failure_reason = str(exc)
        _compensate(inventory, order, attempted)

    # Step 3: persist the final state.
    db.commit()
    db.refresh(order)
    return order
