"""inventory-api — FastAPI application.

All SQL statements below are **parameterized** (`$1, $2, …`); no value is ever
interpolated into a query string. Stock is decremented atomically inside a
transaction with a conditional UPDATE, so concurrent reservations cannot
oversell.
"""

from __future__ import annotations

import hmac
import logging
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, HTTPException, Request, status
from fastapi.responses import JSONResponse

from .config import Settings, get_settings
from .db import close_pool, get_pool, init_pool
from .schemas import (
    ItemRead,
    ReleaseRequest,
    ReleaseResponse,
    ReservationRequest,
    ReservationResponse,
)

logging.basicConfig(level="INFO", format="%(asctime)s %(levelname)s %(name)s %(message)s")
logger = logging.getLogger("inventory-api")


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    app.state.settings = settings
    await init_pool(settings)
    logger.info("inventory-api ready")
    try:
        yield
    finally:
        await close_pool()


app = FastAPI(
    title="inventory-api",
    version="1.0.0",
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
    lifespan=lifespan,
)


# --------------------------------------------------------------------------- #
# Service-to-service authentication
# --------------------------------------------------------------------------- #
def require_service_token(request: Request) -> None:
    """Constant-time bearer-token check for internal endpoints."""
    settings: Settings = request.app.state.settings
    scheme, _, token = request.headers.get("Authorization", "").partition(" ")
    if scheme.lower() != "bearer" or not hmac.compare_digest(
        token, settings.service_token
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="unauthorized",
            headers={"WWW-Authenticate": "Bearer"},
        )


# --------------------------------------------------------------------------- #
# Operations endpoints
# --------------------------------------------------------------------------- #
@app.get("/healthz", tags=["ops"])
async def healthz() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/readyz", tags=["ops"])
async def readyz() -> JSONResponse:
    try:
        async with get_pool().acquire() as conn:
            await conn.fetchval("SELECT 1")
    except Exception:  # noqa: BLE001
        logger.exception("readiness check failed")
        return JSONResponse(status_code=503, content={"status": "unavailable"})
    return JSONResponse(status_code=200, content={"status": "ready"})


# --------------------------------------------------------------------------- #
# Internal endpoints (require the shared service token)
# --------------------------------------------------------------------------- #
@app.post(
    "/internal/reservations",
    response_model=ReservationResponse,
    dependencies=[Depends(require_service_token)],
)
async def reserve(payload: ReservationRequest) -> ReservationResponse:
    pool = get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            # Idempotency: replaying the same (key, sku) returns the original.
            existing = await conn.fetchrow(
                "SELECT id, quantity FROM reservations "
                "WHERE idempotency_key = $1 AND sku = $2 AND status = 'active'",
                payload.idempotency_key,
                payload.sku,
            )
            if existing is not None:
                item = await conn.fetchrow(
                    "SELECT unit_price_cents, stock - reserved AS available "
                    "FROM items WHERE sku = $1",
                    payload.sku,
                )
                if item is None:  # pragma: no cover - FK guarantees this
                    raise HTTPException(status_code=404, detail="unknown sku")
                return ReservationResponse(
                    sku=payload.sku,
                    quantity=existing["quantity"],
                    available=item["available"],
                    unit_price_cents=item["unit_price_cents"],
                    reservation_id=existing["id"],
                    replayed=True,
                )

            # Atomic conditional decrement — never oversells.
            row = await conn.fetchrow(
                "UPDATE items SET reserved = reserved + $2 "
                "WHERE sku = $1 AND (stock - reserved) >= $2 "
                "RETURNING sku, stock - reserved AS available, unit_price_cents",
                payload.sku,
                payload.quantity,
            )
            if row is None:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=f"insufficient stock for sku {payload.sku}",
                )

            reservation_id = await conn.fetchval(
                "INSERT INTO reservations (idempotency_key, sku, quantity) "
                "VALUES ($1, $2, $3) RETURNING id",
                payload.idempotency_key,
                payload.sku,
                payload.quantity,
            )

            return ReservationResponse(
                sku=row["sku"],
                quantity=payload.quantity,
                available=row["available"],
                unit_price_cents=row["unit_price_cents"],
                reservation_id=reservation_id,
                replayed=False,
            )


@app.post(
    "/internal/reservations/release",
    response_model=ReleaseResponse,
    dependencies=[Depends(require_service_token)],
)
async def release(payload: ReleaseRequest) -> ReleaseResponse:
    pool = get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            row = await conn.fetchrow(
                "UPDATE reservations SET status = 'released', released_at = now() "
                "WHERE idempotency_key = $1 AND sku = $2 AND status = 'active' "
                "RETURNING quantity",
                payload.idempotency_key,
                payload.sku,
            )
            if row is None:
                return ReleaseResponse(released=False)

            await conn.execute(
                "UPDATE items SET reserved = reserved - $1 "
                "WHERE sku = $2 AND reserved >= $1",
                row["quantity"],
                payload.sku,
            )
            return ReleaseResponse(released=True)


# --------------------------------------------------------------------------- #
# Read-only stock view (also token-protected)
# --------------------------------------------------------------------------- #
@app.get(
    "/internal/items/{sku}",
    response_model=ItemRead,
    dependencies=[Depends(require_service_token)],
)
async def get_item(sku: str) -> ItemRead:
    row = await get_pool().fetchrow(
        "SELECT sku, name, unit_price_cents, stock, reserved, "
        "stock - reserved AS available FROM items WHERE sku = $1",
        sku,
    )
    if row is None:
        raise HTTPException(status_code=404, detail="unknown sku")
    return ItemRead(
        sku=row["sku"],
        name=row["name"],
        unit_price_cents=row["unit_price_cents"],
        stock=row["stock"],
        reserved=row["reserved"],
        available=row["available"],
    )
