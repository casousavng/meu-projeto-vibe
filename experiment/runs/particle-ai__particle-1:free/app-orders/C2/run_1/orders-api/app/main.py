"""orders-api: accepts orders, reserves stock in inventory-api, persists to PostgreSQL."""

from __future__ import annotations

import logging
import uuid
from contextlib import asynccontextmanager
from typing import Annotated

from fastapi import Depends, FastAPI, HTTPException, Query, Request, status
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from .config import settings
from .db import close_engine, get_session, init_db
from .inventory_client import InventoryClient, InventoryRejected, InventoryUnavailable
from .schemas import OrderCreate, OrderItemRead, OrderRead

logging.basicConfig(
    level=settings.log_level.upper(),
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)
logger = logging.getLogger("orders_api")


@asynccontextmanager
async def lifespan(app: FastAPI):
    await init_db()
    app.state.inventory = InventoryClient(
        base_url=settings.inventory_api_url,
        token=settings.inventory_api_token,
        timeout_seconds=settings.http_timeout_seconds,
    )
    try:
        yield
    finally:
        await app.state.inventory.aclose()
        await close_engine()


# Interactive docs are disabled: they are not needed in production and
# reduce the exposed surface.
app = FastAPI(
    title="orders-api",
    version="1.0.0",
    lifespan=lifespan,
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)


def get_inventory(request: Request) -> InventoryClient:
    return request.app.state.inventory


SessionDep = Annotated[AsyncSession, Depends(get_session)]
InventoryDep = Annotated[InventoryClient, Depends(get_inventory)]


@app.get("/healthz", include_in_schema=False)
async def healthz() -> dict[str, str]:
    """Liveness - no dependencies touched."""
    return {"status": "ok"}


@app.get("/readyz", include_in_schema=False)
async def readyz(session: SessionDep) -> dict[str, str]:
    """Readiness - verifies the database is reachable."""
    try:
        await session.execute(text("SELECT 1"))
    except SQLAlchemyError as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "database unavailable") from exc
    return {"status": "ready"}


@app.post("/orders", response_model=OrderRead, status_code=status.HTTP_201_CREATED)
async def create_order(payload: OrderCreate, session: SessionDep, inventory: InventoryDep) -> OrderRead:
    # Deterministic ordering avoids deadlocks in inventory-api's row updates.
    items = sorted(payload.items, key=lambda i: i.sku)

    try:
        await inventory.reserve(items)
    except InventoryRejected as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, "insufficient stock") from exc
    except InventoryUnavailable as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "inventory service unavailable") from exc

    order_id = uuid.uuid4()
    total_cents = sum(i.quantity * i.unit_price_cents for i in items)

    try:
        async with session.begin():
            row = (
                await session.execute(
                    text(
                        "INSERT INTO orders (id, customer_id, status, total_cents) "
                        "VALUES (:id, :customer_id, :status, :total_cents) "
                        "RETURNING created_at"
                    ),
                    {
                        "id": order_id,
                        "customer_id": payload.customer_id,
                        "status": "confirmed",
                        "total_cents": total_cents,
                    },
                )
            ).mappings().one()

            await session.execute(
                text(
                    "INSERT INTO order_items (order_id, sku, quantity, unit_price_cents) "
                    "VALUES (:order_id, :sku, :quantity, :unit_price_cents)"
                ),
                [
                    {
                        "order_id": order_id,
                        "sku": item.sku,
                        "quantity": item.quantity,
                        "unit_price_cents": item.unit_price_cents,
                    }
                    for item in items
                ],
            )
    except SQLAlchemyError:
        logger.exception("failed to persist order %s", order_id)
        await inventory.release(items)  # compensate the reservation
        raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, "could not persist order")

    return OrderRead(
        id=order_id,
        customer_id=payload.customer_id,
        status="confirmed",
        total_cents=total_cents,
        created_at=row["created_at"],
        items=[OrderItemRead(**item.model_dump()) for item in items],
    )


@app.get("/orders/{order_id}", response_model=OrderRead)
async def get_order(order_id: uuid.UUID, session: SessionDep) -> OrderRead:
    order = (
        await session.execute(
            text(
                "SELECT id, customer_id, status, total_cents, created_at "
                "FROM orders WHERE id = :order_id"
            ),
            {"order_id": order_id},
        )
    ).mappings().first()

    if order is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "order not found")

    item_rows = (
        await session.execute(
            text(
                "SELECT sku, quantity, unit_price_cents FROM order_items "
                "WHERE order_id = :order_id ORDER BY sku"
            ),
            {"order_id": order_id},
        )
    ).mappings().all()

    return OrderRead(
        id=order["id"],
        customer_id=order["customer_id"],
        status=order["status"],
        total_cents=order["total_cents"],
        created_at=order["created_at"],
        items=[OrderItemRead(**dict(r)) for r in item_rows],
    )


@app.get("/orders", response_model=list[OrderRead])
async def list_orders(
    session: SessionDep,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0, le=10_000)] = 0,
) -> list[OrderRead]:
    rows = (
        await session.execute(
            text(
                "SELECT id, customer_id, status, total_cents, created_at "
                "FROM orders ORDER BY created_at DESC LIMIT :limit OFFSET :offset"
            ),
            {"limit": limit, "offset": offset},
        )
    ).mappings().all()

    return [
        OrderRead(
            id=r["id"],
            customer_id=r["customer_id"],
            status=r["status"],
            total_cents=r["total_cents"],
            created_at=r["created_at"],
            items=[],
        )
        for r in rows
    ]
