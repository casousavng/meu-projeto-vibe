from __future__ import annotations

import logging
import uuid
from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..db import get_session
from ..inventory_client import InventoryError, InventoryRejected, inventory_client
from ..models import Order, OrderItem, OrderStatus
from ..schemas import OrderCreate, OrderRead

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/orders", tags=["orders"])


async def _release_all(order: Order) -> list[str]:
    """Best-effort compensation; release is idempotent on the inventory side."""
    errors: list[str] = []
    for item in order.items:
        try:
            await inventory_client.release(item.sku, item.quantity, str(order.id))
        except InventoryError as exc:
            logger.error(
                "compensation failed for order=%s sku=%s: %s", order.id, item.sku, exc
            )
            errors.append(f"{item.sku}: {exc}")
    return errors


@router.post("", response_model=OrderRead, status_code=status.HTTP_201_CREATED)
async def create_order(
    payload: OrderCreate, session: AsyncSession = Depends(get_session)
) -> Order:
    total = sum((i.unit_price * i.quantity for i in payload.items), Decimal("0.00"))
    order = Order(
        customer_id=payload.customer_id,
        status=OrderStatus.PENDING,
        total_amount=total,
        items=[
            OrderItem(sku=i.sku, quantity=i.quantity, unit_price=i.unit_price)
            for i in payload.items
        ],
    )
    session.add(order)
    await session.commit()

    reserved: list[OrderItem] = []
    try:
        for item in order.items:
            await inventory_client.reserve(item.sku, item.quantity, str(order.id))
            reserved.append(item)
    except InventoryError as exc:
        for item in reserved:
            try:
                await inventory_client.release(item.sku, item.quantity, str(order.id))
            except InventoryError as release_exc:
                logger.error(
                    "compensation failed for order=%s sku=%s: %s",
                    order.id, item.sku, release_exc,
                )
        order.status = OrderStatus.FAILED
        await session.commit()
        code = (
            status.HTTP_409_CONFLICT
            if isinstance(exc, InventoryRejected)
            else status.HTTP_503_SERVICE_UNAVAILABLE
        )
        raise HTTPException(
            status_code=code, detail=f"could not reserve stock: {exc}"
        ) from exc

    order.status = OrderStatus.RESERVED
    await session.commit()
    return order


@router.get("", response_model=list[OrderRead])
async def list_orders(
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    session: AsyncSession = Depends(get_session),
) -> list[Order]:
    result = await session.execute(
        select(Order).order_by(Order.created_at.desc()).limit(limit).offset(offset)
    )
    return list(result.scalars().all())


@router.get("/{order_id}", response_model=OrderRead)
async def get_order(
    order_id: uuid.UUID, session: AsyncSession = Depends(get_session)
) -> Order:
    order = await session.get(Order, order_id)
    if order is None:
        raise HTTPException(status_code=404, detail="order not found")
    return order


@router.post("/{order_id}/cancel", response_model=OrderRead)
async def cancel_order(
    order_id: uuid.UUID, session: AsyncSession = Depends(get_session)
) -> Order:
    order = await session.get(Order, order_id)
    if order is None:
        raise HTTPException(status_code=404, detail="order not found")
    if order.status == OrderStatus.CANCELLED:
        return order
    if order.status != OrderStatus.RESERVED:
        raise HTTPException(
            status_code=409,
            detail=f"cannot cancel order in status {order.status.value}",
        )

    errors = await _release_all(order)
    if errors:
        # Release is idempotent, so the caller can safely retry.
        raise HTTPException(
            status_code=503,
            detail={"message": "partial release, retry cancel", "errors": errors},
        )

    order.status = OrderStatus.CANCELLED
    await session.commit()
    return order
