import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..db import get_session
from ..inventory_client import (
    InventoryClient,
    InventoryRejected,
    InventoryUnavailable,
)
from ..models import Order, OrderItem
from ..schemas import OrderCreate, OrderOut

router = APIRouter()


def get_inventory_client(request: Request) -> InventoryClient:
    return request.app.state.inventory


SessionDep = Annotated[AsyncSession, Depends(get_session)]
InventoryDep = Annotated[InventoryClient, Depends(get_inventory_client)]


@router.post("", response_model=OrderOut, status_code=status.HTTP_201_CREATED)
async def create_order(
    payload: OrderCreate,
    session: SessionDep,
    inventory: InventoryDep,
) -> Order:
    order_id = uuid.uuid4()
    items = [item.model_dump() for item in payload.items]
    total_cents = sum(i["quantity"] * i["unit_price_cents"] for i in items)

    # 1. Reserve stock first (idempotent on order_id).
    try:
        await inventory.reserve(order_id, items)
    except InventoryRejected as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"message": "inventory reservation rejected", "inventory": exc.detail},
        ) from exc
    except InventoryUnavailable as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="inventory service unavailable",
        ) from exc

    # 2. Persist the order.
    order = Order(
        id=order_id,
        customer_id=payload.customer_id,
        status="confirmed",
        total_cents=total_cents,
        items=[OrderItem(**item) for item in items],
    )
    session.add(order)
    try:
        await session.commit()
    except Exception as exc:
        await session.rollback()
        await inventory.release(order_id)  # compensate
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="failed to persist order",
        ) from exc

    result = await session.execute(select(Order).where(Order.id == order_id))
    return result.scalar_one()


@router.get("", response_model=list[OrderOut])
async def list_orders(
    session: SessionDep,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> list[Order]:
    result = await session.execute(
        select(Order).order_by(Order.created_at.desc()).limit(limit).offset(offset)
    )
    return list(result.scalars().all())


@router.get("/{order_id}", response_model=OrderOut)
async def get_order(order_id: uuid.UUID, session: SessionDep) -> Order:
    result = await session.execute(select(Order).where(Order.id == order_id))
    order = result.scalar_one_or_none()
    if order is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="order not found")
    return order
