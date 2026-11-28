from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..db import get_session
from ..models import InventoryItem, Reservation, ReservationLine
from ..schemas import (
    InventoryItemIn,
    InventoryItemOut,
    ReservationIn,
    ReservationOut,
)

router = APIRouter(prefix="/inventory", tags=["inventory"])

SessionDep = Annotated[AsyncSession, Depends(get_session)]


@router.get("", response_model=list[InventoryItemOut])
async def list_items(
    session: SessionDep,
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
) -> list[InventoryItem]:
    result = await session.execute(
        select(InventoryItem).order_by(InventoryItem.sku).limit(limit).offset(offset)
    )
    return list(result.scalars().all())


# --- Reservations (declared before /{sku} so the literal path wins) ---------


@router.post(
    "/reservations",
    response_model=ReservationOut,
    status_code=status.HTTP_201_CREATED,
)
async def create_reservation(payload: ReservationIn, session: SessionDep) -> Reservation:
    # Idempotency: a retry for the same order returns the existing reservation.
    existing = await session.scalar(
        select(Reservation).where(Reservation.order_id == payload.order_id)
    )
    if existing is not None:
        return existing

    requested: dict[str, int] = {}
    for line in payload.items:
        requested[line.sku] = requested.get(line.sku, 0) + line.quantity

    skus = sorted(requested)
    rows = (
        await session.execute(
            select(InventoryItem)
            .where(InventoryItem.sku.in_(skus))
            .order_by(InventoryItem.sku)
            .with_for_update()
        )
    ).scalars().all()
    by_sku = {row.sku: row for row in rows}

    missing = [sku for sku in skus if sku not in by_sku]
    if missing:
        await session.rollback()
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"message": "unknown sku", "skus": missing},
        )

    for sku, quantity in requested.items():
        item = by_sku[sku]
        if item.quantity_available < quantity:
            await session.rollback()
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={
                    "message": "insufficient stock",
                    "sku": sku,
                    "available": item.quantity_available,
                    "requested": quantity,
                },
            )

    for sku, quantity in requested.items():
        item = by_sku[sku]
        item.quantity_available -= quantity
        item.quantity_reserved += quantity

    reservation = Reservation(
        order_id=payload.order_id,
        status="reserved",
        lines=[
            ReservationLine(sku=sku, quantity=quantity)
            for sku, quantity in requested.items()
        ],
    )
    session.add(reservation)
    await session.commit()

    result = await session.execute(
        select(Reservation).where(Reservation.id == reservation.id)
    )
    return result.scalar_one()


@router.delete("/reservations/{order_id}", status_code=status.HTTP_204_NO_CONTENT)
async def release_reservation(order_id: UUID, session: SessionDep) -> None:
    reservation = await session.scalar(
        select(Reservation)
        .where(Reservation.order_id == order_id)
        .with_for_update()
    )
    if reservation is None or reservation.status == "released":
        return None

    skus = sorted({line.sku for line in reservation.lines})
    rows = (
        await session.execute(
            select(InventoryItem)
            .where(InventoryItem.sku.in_(skus))
            .order_by(InventoryItem.sku)
            .with_for_update()
        )
    ).scalars().all()
    by_sku = {row.sku: row for row in rows}

    for line in reservation.lines:
        item = by_sku.get(line.sku)
        if item is None:
            continue
        item.quantity_available += line.quantity
        item.quantity_reserved = max(0, item.quantity_reserved - line.quantity)

    reservation.status = "released"
    await session.commit()
    return None


# --- Item CRUD --------------------------------------------------------------


@router.get("/{sku}", response_model=InventoryItemOut)
async def get_item(sku: str, session: SessionDep) -> InventoryItem:
    item = await session.get(InventoryItem, sku)
    if item is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="sku not found")
    return item


@router.put("/{sku}", response_model=InventoryItemOut)
async def upsert_item(
    sku: str, payload: InventoryItemIn, session: SessionDep
) -> InventoryItem:
    item = await session.get(InventoryItem, sku)
    if item is None:
        item = InventoryItem(sku=sku, **payload.model_dump())
        session.add(item)
    else:
        item.name = payload.name
        item.quantity_available = payload.quantity_available
        item.unit_price_cents = payload.unit_price_cents

    await session.commit()
    await session.refresh(item)
    return item
