"""orders-api — FastAPI application.

All SQL statements below are **parameterized** (`$1, $2, …`); no value is ever
interpolated into a query string.
"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from uuid import UUID, uuid4

from fastapi import FastAPI, HTTPException, Request, status
from fastapi.responses import JSONResponse

from .config import Settings, get_settings
from .db import close_pool, get_pool, init_pool
from .inventory_client import InventoryClient, InventoryError
from .schemas import OrderCreate, OrderItemRead, OrderRead, ReservationResponse

logging.basicConfig(level="INFO", format="%(asctime)s %(levelname)s %(name)s %(message)s")
logger = logging.getLogger("orders-api")


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    app.state.settings = settings
    app.state.inventory = InventoryClient(settings)
    await init_pool(settings)
    logger.info("orders-api ready")
    try:
        yield
    finally:
        await close_pool()
        await app.state.inventory.aclose()


app = FastAPI(
    title="orders-api",
    version="1.0.0",
    docs_url=None,          # do not expose API docs in production
    redoc_url=None,
    openapi_url=None,
    lifespan=lifespan,
)


# --------------------------------------------------------------------------- #
# Operations endpoints
# --------------------------------------------------------------------------- #
@app.get("/healthz", tags=["ops"])
async def healthz() -> dict[str, str]:
    """Liveness: process is up. Does not touch dependencies."""
    return {"status": "ok"}


@app.get("/readyz", tags=["ops"])
async def readyz() -> JSONResponse:
    """Readiness: database reachable."""
    try:
        async with get_pool().acquire() as conn:
            await conn.fetchval("SELECT 1")
    except Exception:  # noqa: BLE001 - report, never leak details
        logger.exception("readiness check failed")
        return JSONResponse(status_code=503, content={"status": "unavailable"})
    return JSONResponse(status_code=200, content={"status": "ready"})


# --------------------------------------------------------------------------- #
# Order endpoints
# --------------------------------------------------------------------------- #
async def _release_all(client: InventoryClient, order_id: UUID, payload: OrderCreate) -> None:
    """Best-effort compensation: give back any stock we already reserved."""
    for item in payload.items:
        try:
            await client.release(sku=item.sku, idempotency_key=order_id)
        except InventoryError:
            logger.warning(
                "failed to release reservation sku=%s order=%s", item.sku, order_id
            )


@app.post("/orders", response_model=OrderRead, status_code=status.HTTP_201_CREATED)
async def create_order(payload: OrderCreate, request: Request) -> OrderRead:
    settings: Settings = request.app.state.settings
    client: InventoryClient = request.app.state.inventory
    order_id = uuid4()

    # 1) Reserve stock in inventory-api (idempotent per order id).
    reservations: list[ReservationResponse] = []
    try:
        for item in payload.items:
            reservations.append(
                await client.reserve(
                    sku=item.sku,
                    quantity=item.quantity,
                    idempotency_key=order_id,
                )
            )
    except InventoryError as exc:
        await _release_all(client, order_id, payload)
        code = (
            status.HTTP_409_CONFLICT
            if exc.status_code == 409
            else status.HTTP_503_SERVICE_UNAVAILABLE
        )
        raise HTTPException(status_code=code, detail=str(exc)) from exc

    total_cents = sum(r.unit_price_cents * r.quantity for r in reservations)

    # 2) Persist the order atomically.
    try:
        async with get_pool().acquire() as conn:
            async with conn.transaction():
                row = await conn.fetchrow(
                    "INSERT INTO orders (id, customer_email, status, total_cents) "
                    "VALUES ($1, $2, $3, $4) RETURNING created_at",
                    order_id,
                    payload.customer_email,
                    "created",
                    total_cents,
                )
                for item, reservation in zip(payload.items, reservations):
                    await conn.execute(
                        "INSERT INTO order_items "
                        "(order_id, sku, quantity, unit_price_cents) "
                        "VALUES ($1, $2, $3, $4)",
                        order_id,
                        item.sku,
                        item.quantity,
                        reservation.unit_price_cents,
                    )
    except Exception:  # noqa: BLE001
        logger.exception("failed to persist order %s; releasing reservations", order_id)
        await _release_all(client, order_id, payload)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="failed to persist order",
        ) from None

    return OrderRead(
        id=order_id,
        customer_email=payload.customer_email,
        status="created",
        total_cents=total_cents,
        created_at=row["created_at"],
        items=[
            OrderItemRead(
                sku=item.sku,
                quantity=item.quantity,
                unit_price_cents=reservation.unit_price_cents,
            )
            for item, reservation in zip(payload.items, reservations)
        ],
    )


@app.get("/orders/{order_id}", response_model=OrderRead)
async def get_order(order_id: UUID) -> OrderRead:
    pool = get_pool()
    order = await pool.fetchrow(
        "SELECT id, customer_email, status, total_cents, created_at "
        "FROM orders WHERE id = $1",
        order_id,
    )
    if order is None:
        raise HTTPException(status_code=404, detail="order not found")

    rows = await pool.fetch(
        "SELECT sku, quantity, unit_price_cents FROM order_items "
        "WHERE order_id = $1 ORDER BY id",
        order_id,
    )
    return OrderRead(
        id=order["id"],
        customer_email=order["customer_email"],
        status=order["status"],
        total_cents=order["total_cents"],
        created_at=order["created_at"],
        items=[
            OrderItemRead(
                sku=r["sku"], quantity=r["quantity"], unit_price_cents=r["unit_price_cents"]
            )
            for r in rows
        ],
    )
