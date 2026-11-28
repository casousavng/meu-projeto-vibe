"""Order endpoints. Every SQL statement is parameterized."""

import logging
import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from psycopg_pool import AsyncConnectionPool

from ..clients.inventory import (
    InsufficientStock,
    InventoryClient,
    InventoryUnavailable,
)
from ..schemas import OrderCreate, OrderItemRead, OrderRead, OrderSummary

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/orders", tags=["orders"])

_SELECT_ORDER = (
    "SELECT id, customer_id, status, total_cents, created_at "
    "FROM orders WHERE id = %s"
)
_SELECT_ITEMS = (
    "SELECT sku, quantity, unit_price_cents FROM order_items "
    "WHERE order_id = %s ORDER BY sku"
)


def get_pool(request: Request) -> AsyncConnectionPool:
    return request.app.state.db


def get_inventory(request: Request) -> InventoryClient:
    return request.app.state.inventory


@router.post("", response_model=OrderRead, status_code=status.HTTP_201_CREATED)
async def create_order(
    payload: OrderCreate,
    pool: Annotated[AsyncConnectionPool, Depends(get_pool)],
    inventory: Annotated[InventoryClient, Depends(get_inventory)],
) -> OrderRead:
    order_id = uuid.uuid4()
    reservation_id: str | None = None

    try:
        # 1) Reserve stock in inventory-api (HTTP, bearer-token protected).
        reservation = await inventory.reserve(
            [{"sku": item.sku, "quantity": item.quantity} for item in payload.items]
        )
        reservation_id = reservation.id

        # 2) Persist the order + line items atomically.
        async with pool.connection() as conn:
            async with conn.transaction():
                await conn.execute(
                    "INSERT INTO orders (id, customer_id, status, total_cents) "
                    "VALUES (%s, %s, %s, %s)",
                    (order_id, payload.customer_id, "created", reservation.total_cents),
                )
                for item in reservation.items:
                    await conn.execute(
                        "INSERT INTO order_items "
                        "(order_id, sku, quantity, unit_price_cents) "
                        "VALUES (%s, %s, %s, %s)",
                        (
                            order_id,
                            item.sku,
                            item.quantity,
                            item.unit_price_cents,
                        ),
                    )
                row = await (
                    await conn.execute(_SELECT_ORDER, (order_id,))
                ).fetchone()

        if row is None:  # pragma: no cover - defensive
            raise RuntimeError("order vanished after insert")

        return OrderRead(
            id=row["id"],
            customer_id=row["customer_id"],
            status=row["status"],
            total_cents=row["total_cents"],
            created_at=row["created_at"],
            items=[
                OrderItemRead(
                    sku=item.sku,
                    quantity=item.quantity,
                    unit_price_cents=item.unit_price_cents,
                )
                for item in reservation.items
            ],
        )

    except InsufficientStock as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail=exc.message
        ) from exc
    except InventoryUnavailable:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="inventory service unavailable",
        ) from None
    except Exception:
        logger.exception("order creation failed for order %s", order_id)
        if reservation_id is not None:
            # Compensating action: give the stock back.
            await inventory.release(reservation_id)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="internal server error",
        ) from None


@router.get("", response_model=list[OrderSummary])
async def list_orders(
    pool: Annotated[AsyncConnectionPool, Depends(get_pool)],
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0, le=100000)] = 0,
) -> list[OrderSummary]:
    async with pool.connection() as conn:
        rows = await (
            await conn.execute(
                "SELECT id, customer_id, status, total_cents, created_at "
                "FROM orders ORDER BY created_at DESC LIMIT %s OFFSET %s",
                (limit, offset),
            )
        ).fetchall()
    return [OrderSummary(**row) for row in rows]


@router.get("/{order_id}", response_model=OrderRead)
async def get_order(
    order_id: uuid.UUID,
    pool: Annotated[AsyncConnectionPool, Depends(get_pool)],
) -> OrderRead:
    async with pool.connection() as conn:
        row = await (await conn.execute(_SELECT_ORDER, (order_id,))).fetchone()
        if row is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="order not found"
            )
        item_rows = await (
            await conn.execute(_SELECT_ITEMS, (order_id,))
        ).fetchall()

    return OrderRead(
        id=row["id"],
        customer_id=row["customer_id"],
        status=row["status"],
        total_cents=row["total_cents"],
        created_at=row["created_at"],
        items=[OrderItemRead(**item) for item in item_rows],
    )
