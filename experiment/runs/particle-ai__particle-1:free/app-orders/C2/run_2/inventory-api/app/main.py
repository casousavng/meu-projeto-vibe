"""inventory-api — authoritative stock ledger.

All SQL uses asyncpg positional parameters ($1, $2, ...). No query is ever
built by string concatenation or f-strings.
"""

from __future__ import annotations

import hmac
import logging
from contextlib import asynccontextmanager
from typing import Annotated, AsyncIterator

from fastapi import Depends, FastAPI, Header, HTTPException, status
from pydantic import BaseModel, ConfigDict, Field

from .config import get_settings
from .db import close_pool, get_pool, init_pool

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
logger = logging.getLogger("inventory-api")


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    await init_pool()
    try:
        yield
    finally:
        await close_pool()


app = FastAPI(
    title="inventory-api",
    version="1.0.0",
    lifespan=lifespan,
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)


# --------------------------------------------------------------------------
# Models
# --------------------------------------------------------------------------
class InventoryItem(BaseModel):
    sku: str
    quantity_available: int
    quantity_reserved: int


class StockChange(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sku: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9._-]+$")
    quantity: int = Field(gt=0, le=10_000)


# --------------------------------------------------------------------------
# Service-to-service authentication
# --------------------------------------------------------------------------
async def require_internal_token(
    x_internal_token: Annotated[str, Header(alias="X-Internal-Token")] = "",
) -> None:
    expected = get_settings().internal_api_token.get_secret_value()
    if not hmac.compare_digest(x_internal_token.encode(), expected.encode()):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="unauthorized")


# --------------------------------------------------------------------------
# Health endpoints
# --------------------------------------------------------------------------
@app.get("/healthz", include_in_schema=False)
async def healthz() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/readyz", include_in_schema=False)
async def readyz() -> dict[str, str]:
    try:
        await get_pool().fetchval("SELECT 1")
    except Exception:  # noqa: BLE001
        raise HTTPException(status_code=503, detail="database unavailable") from None
    return {"status": "ready"}


# --------------------------------------------------------------------------
# Routes
# --------------------------------------------------------------------------
@app.get(
    "/inventory/{sku}",
    response_model=InventoryItem,
    dependencies=[Depends(require_internal_token)],
)
async def read_item(sku: str) -> InventoryItem:
    row = await get_pool().fetchrow(
        """
        SELECT sku, quantity_available, quantity_reserved
          FROM inventory
         WHERE sku = $1
        """,
        sku,
    )
    if row is None:
        raise HTTPException(status_code=404, detail="sku not found")
    return InventoryItem(**dict(row))


@app.post(
    "/inventory/reserve",
    response_model=InventoryItem,
    dependencies=[Depends(require_internal_token)],
)
async def reserve_stock(payload: StockChange) -> InventoryItem:
    return await _adjust(payload, direction=-1)


@app.post(
    "/inventory/release",
    response_model=InventoryItem,
    dependencies=[Depends(require_internal_token)],
)
async def release_stock(payload: StockChange) -> InventoryItem:
    return await _adjust(payload, direction=1)


async def _adjust(payload: StockChange, direction: int) -> InventoryItem:
    """Atomically move stock between 'available' and 'reserved'."""
    pool = get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            row = await conn.fetchrow(
                """
                SELECT quantity_available, quantity_reserved
                  FROM inventory
                 WHERE sku = $1
                   FOR UPDATE
                """,
                payload.sku,
            )
            if row is None:
                raise HTTPException(status_code=404, detail="sku not found")

            available: int = row["quantity_available"]
            reserved: int = row["quantity_reserved"]

            if direction < 0:
                if available < payload.quantity:
                    raise HTTPException(status_code=409, detail="insufficient stock")
                new_available = available - payload.quantity
                new_reserved = reserved + payload.quantity
            else:
                if reserved < payload.quantity:
                    raise HTTPException(
                        status_code=409, detail="release exceeds reserved quantity"
                    )
                new_available = available + payload.quantity
                new_reserved = reserved - payload.quantity

            updated = await conn.fetchrow(
                """
                UPDATE inventory
                   SET quantity_available = $1,
                       quantity_reserved  = $2,
                       updated_at         = now()
                 WHERE sku = $3
             RETURNING sku, quantity_available, quantity_reserved
                """,
                new_available,
                new_reserved,
                payload.sku,
            )

    if updated is None:  # pragma: no cover - defensive
        raise HTTPException(status_code=500, detail="inventory update failed")
    return InventoryItem(**dict(updated))
