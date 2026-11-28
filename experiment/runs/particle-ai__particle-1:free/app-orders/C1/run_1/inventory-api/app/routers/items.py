from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..db import get_session
from ..models import InventoryItem, Reservation, ReservationStatus
from ..schemas import (
    ItemCreate,
    ItemRead,
    ItemUpdate,
    ReleaseRequest,
    ReservationRead,
    ReserveRequest,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/items", tags=["items"])


async def _lock_item(session: AsyncSession, sku: str) -> InventoryItem | None:
    """Fetch the item row with a pessimistic write lock."""
    return await session.get(InventoryItem, sku, with_for_update=True)


async def _get_reservation(
    session: AsyncSession, order_id: str, sku: str
) -> Reservation | None:
    stmt = select(Reservation).where(
        Reservation.order_id == order_id, Reservation.sku == sku
    )
    return (await session.execute(stmt)).scalar_one_or_none()


@router.get("", response_model=list[ItemRead])
async def list_items(
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
    session: AsyncSession = Depends(get_session),
) -> list[InventoryItem]:
    result = await session.execute(
        select(InventoryItem).order_by(InventoryItem.sku).limit(limit).offset(offset)
    )
    return list(result.scalars().all())


@router.post("", response_model=ItemRead, status_code=status.HTTP_201_CREATED)
async def create_item(
    payload: ItemCreate, session: AsyncSession = Depends(get_session)
) -> InventoryItem:
    if await session.get(InventoryItem, payload.sku) is not None:
        raise HTTPException(
            status_code=409, detail=f"sku '{payload.sku}' already exists"
        )
    item = InventoryItem(
        sku=payload.sku,
        name=payload.name,
        quantity_available=payload.quantity_available,
        quantity_reserved=0,
    )
    session.add(item)
    await session.commit()
    return item


@router.get("/{sku}", response_model=ItemRead)
async def get_item(
    sku: str, session: AsyncSession = Depends(get_session)
) -> InventoryItem:
    item = await session.get(InventoryItem, sku)
    if item is None:
        raise HTTPException(status_code=404, detail=f"unknown sku '{sku}'")
    return item


@router.patch("/{sku}", response_model=ItemRead)
async def update_item(
    sku: str, payload: ItemUpdate, session: AsyncSession = Depends(get_session)
) -> InventoryItem:
    item = await _lock_item(session, sku)
    if item is None:
        raise HTTPException(status_code=404, detail=f"unknown sku '{sku}'")
    if payload.name is not None:
        item.name = payload.name
    if payload.quantity_available is not None:
        item.quantity_available = payload.quantity_available
    await session.commit()
    return item


@router.post("/{sku}/reserve", response_model=ReservationRead)
async def reserve(
    sku: str, payload: ReserveRequest, session: AsyncSession = Depends(get_session)
) -> Reservation:
    item = await _lock_item(session, sku)
    if item is None:
        raise HTTPException(status_code=404, detail=f"unknown sku '{sku}'")

    existing = await _get_reservation(session, payload.order_id, sku)
    if existing is not None and existing.status == ReservationStatus.ACTIVE:
        if existing.quantity != payload.quantity:
            raise HTTPException(
                status_code=409,
                detail="conflicting reservation for this order/sku",
            )
        return existing  # idempotent replay

    if item.quantity_available < payload.quantity:
        raise HTTPException(
            status_code=409,
            detail=(
                f"insufficient stock for '{sku}': requested {payload.quantity}, "
                f"available {item.quantity_available}"
            ),
        )

    item.quantity_available -= payload.quantity
    item.quantity_reserved += payload.quantity

    if existing is None:
        existing = Reservation(
            order_id=payload.order_id,
            sku=sku,
            quantity=payload.quantity,
            status=ReservationStatus.ACTIVE,
        )
        session.add(existing)
    else:
        existing.quantity = payload.quantity
        existing.status = ReservationStatus.ACTIVE

    await session.commit()
    logger.info(
        "reserved sku=%s qty=%d order=%s", sku, payload.quantity, payload.order_id
    )
    return existing


@router.post("/{sku}/release", response_model=ReservationRead)
async def release(
    sku: str, payload: ReleaseRequest, session: AsyncSession = Depends(get_session)
) -> Reservation:
    item = await _lock_item(session, sku)
    if item is None:
        raise HTTPException(status_code=404, detail=f"unknown sku '{sku}'")

    reservation = await _get_reservation(session, payload.order_id, sku)
    if reservation is None:
        raise HTTPException(
            status_code=404,
            detail=f"no reservation for order '{payload.order_id}' / sku '{sku}'",
        )
    if reservation.status == ReservationStatus.RELEASED:
        return reservation  # idempotent replay
    if payload.quantity is not None and payload.quantity != reservation.quantity:
        raise HTTPException(
            status_code=409,
            detail="quantity does not match the active reservation",
        )

    item.quantity_available += reservation.quantity
    item.quantity_reserved = max(0, item.quantity_reserved - reservation.quantity)
    reservation.status = ReservationStatus.RELEASED

    await session.commit()
    logger.info(
        "released sku=%s qty=%d order=%s",
        sku, reservation.quantity, payload.order_id,
    )
    return reservation
