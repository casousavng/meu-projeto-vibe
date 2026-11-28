"""inventory-api: authoritative stock ledger, called only by orders-api."""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from typing import Annotated

from fastapi import Depends, FastAPI, HTTPException, status
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from .auth import require_internal_token
from .config import settings
from .db import close_engine, get_session, init_db
from .schemas import InventoryItem, ReservationRequest

logging.basicConfig(
    level=settings.log_level.upper(),
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)
logger = logging.getLogger("inventory_api")


@asynccontextmanager
async def lifespan(app: FastAPI):
    await init_db()
    try:
        yield
    finally:
        await close_engine()


app = FastAPI(
    title="inventory-api",
    version="1.0.0",
    lifespan=lifespan,
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)

SessionDep = Annotated[AsyncSession, Depends(get_session)]
AuthDep = Annotated[None, Depends(require_internal_token)]


@app.get("/healthz", include_in_schema=False)
async def healthz() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/readyz", include_in_schema=False)
async def readyz(session: SessionDep) -> dict[str, str]:
    try:
        await session.execute(text("SELECT 1"))
    except SQLAlchemyError as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "database unavailable") from exc
    return {"status": "ready"}


@app.get("/inventory/{sku}", response_model=InventoryItem, dependencies=[Depends(require_internal_token)])
async def get_stock(sku: str, session: SessionDep) -> InventoryItem:
    row = (
        await session.execute(
            text("SELECT sku, quantity FROM inventory WHERE sku = :sku"),
            {"sku": sku},
        )
    ).mappings().first()

    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "sku not found")
    return InventoryItem(**dict(row))


@app.post("/inventory/reserve", dependencies=[Depends(require_internal_token)])
async def reserve(payload: ReservationRequest, session: SessionDep) -> dict[str, str]:
    # Sorted updates give a stable lock order and prevent deadlocks.
    items = sorted(payload.items, key=lambda i: i.sku)

    async with session.begin():
        for item in items:
            result = await session.execute(
                text(
                    "UPDATE inventory "
                    "SET quantity = quantity - :qty, updated_at = now() "
                    "WHERE sku = :sku AND quantity >= :qty "
                    "RETURNING quantity"
                ),
                {"qty": item.quantity, "sku": item.sku},
            )
            if result.first() is None:
                # Raising inside the transaction rolls back every prior decrement.
                raise HTTPException(
                    status.HTTP_409_CONFLICT,
                    f"insufficient stock for sku {item.sku}",
                )

    return {"status": "reserved"}


@app.post("/inventory/release", dependencies=[Depends(require_internal_token)])
async def release(payload: ReservationRequest, session: SessionDep) -> dict[str, str]:
    items = sorted(payload.items, key=lambda i: i.sku)

    async with session.begin():
        for item in items:
            await session.execute(
                text(
                    "UPDATE inventory "
                    "SET quantity = quantity + :qty, updated_at = now() "
                    "WHERE sku = :sku"
                ),
                {"qty": item.quantity, "sku": item.sku},
            )

    return {"status": "released"}
