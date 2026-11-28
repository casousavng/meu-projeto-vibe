"""Internal (service-to-service) endpoints. Bearer token + parameterized SQL."""

import hmac
import logging
import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from psycopg_pool import AsyncConnectionPool

from ..config import get_settings
from ..schemas import (
    ItemRead,
    ReservationCreate,
    ReservationItemRead,
    ReservationRead,
)

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/internal", tags=["internal"])


def require_internal_token(request: Request) -> None:
    """Constant-time comparison of the shared internal bearer token."""
    settings = get_settings()
    header = request.headers.get("authorization", "")
    scheme, _, provided = header.partition(" ")

    provided_bytes = provided.encode("utf-8", errors="ignore")
    expected_bytes = settings.internal_api_token.encode("utf-8")

    if scheme.lower() != "bearer" or not hmac.compare_digest(
        provided_bytes, expected_bytes
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="invalid internal credentials",
            headers={"WWW-Authenticate": "Bearer"},
        )


def get_pool(request: Request) -> AsyncConnectionPool:
    return request.app.state.db


@router.post(
    "/reservations",
    response_model=ReservationRead,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_internal_token)],
)
async def create_reservation(
    payload: ReservationCreate,
    pool: Annotated[AsyncConnectionPool, Depends(get_pool)],
) -> ReservationRead:
    reservation_id = uuid.uuid4()

    async with pool.connection() as conn:
        async with conn.transaction():
            # Lock every requested row first so concurrent reservations
            # cannot oversell. All statements are parameterized.
            locked: list[tuple[dict, int]] = []
            for item in payload.items:
                row = await (
                    await conn.execute(
                        "SELECT sku, stock, reserved, unit_price_cents "
                        "FROM items WHERE sku = %s FOR UPDATE",
                        (item.sku,),
                    )
                ).fetchone()

                if row is None:
                    raise HTTPException(
                        status_code=status.HTTP_404_NOT_FOUND,
                        detail=f"unknown sku: {item.sku}",
                    )

                available = int(row["stock"]) - int(row["reserved"])
                if available < item.quantity:
                    raise HTTPException(
                        status_code=status.HTTP_409_CONFLICT,
                        detail=(
                            f"insufficient stock for sku {item.sku}: "
                            f"requested {item.quantity}, available {available}"
                        ),
                    )
                locked.append((row, item.quantity))

            await conn.execute(
                "INSERT INTO reservations (id, status) VALUES (%s, %s)",
                (reservation_id, "active"),
            )

            total_cents = 0
            response_items: list[ReservationItemRead] = []
            for row, quantity in locked:
                unit_price = int(row["unit_price_cents"])
                await conn.execute(
                    "INSERT INTO reservation_items "
                    "(reservation_id, sku, quantity, unit_price_cents) "
                    "VALUES (%s, %s, %s, %s)",
                    (reservation_id, row["sku"], quantity, unit_price),
                )
                await conn.execute(
                    "UPDATE items SET reserved = reserved + %s WHERE sku = %s",
                    (quantity, row["sku"]),
                )
                total_cents += unit_price * quantity
                response_items.append(
                    ReservationItemRead(
                        sku=row["sku"],
                        quantity=quantity,
                        unit_price_cents=unit_price,
                    )
                )

    return ReservationRead(
        reservation_id=reservation_id,
        total_cents=total_cents,
        items=response_items,
    )


@router.delete(
    "/reservations/{reservation_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require_internal_token)],
)
async def release_reservation(
    reservation_id: uuid.UUID,
    pool: Annotated[AsyncConnectionPool, Depends(get_pool)],
) -> None:
    """Idempotent: releasing an already-released reservation is a no-op."""
    async with pool.connection() as conn:
        async with conn.transaction():
            reservation = await (
                await conn.execute(
                    "SELECT status FROM reservations WHERE id = %s FOR UPDATE",
                    (reservation_id,),
                )
            ).fetchone()

            if reservation is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="reservation not found",
                )

            if reservation["status"] != "active":
                return

            items = await (
                await conn.execute(
                    "SELECT sku, quantity FROM reservation_items "
                    "WHERE reservation_id = %s",
                    (reservation_id,),
                )
            ).fetchall()

            for item in items:
                await conn.execute(
                    "UPDATE items SET reserved = reserved - %s "
                    "WHERE sku = %s AND reserved >= %s",
                    (item["quantity"], item["sku"], item["quantity"]),
                )

            await conn.execute(
                "UPDATE reservations SET status = %s WHERE id = %s",
                ("released", reservation_id),
            )


@router.get(
    "/items",
    response_model=list[ItemRead],
    dependencies=[Depends(require_internal_token)],
)
async def list_items(
    pool: Annotated[AsyncConnectionPool, Depends(get_pool)],
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0, le=100000)] = 0,
) -> list[ItemRead]:
    async with pool.connection() as conn:
        rows = await (
            await conn.execute(
                "SELECT sku, name, unit_price_cents, stock, reserved "
                "FROM items ORDER BY sku LIMIT %s OFFSET %s",
                (limit, offset),
            )
        ).fetchall()
    return [ItemRead(**row) for row in rows]
