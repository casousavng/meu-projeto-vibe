from contextlib import asynccontextmanager
from typing import Annotated

import asyncpg
from fastapi import FastAPI, HTTPException, Path, Request, status

from app.db import create_db_pool
from app.models import (
    ItemResponse,
    ItemUpsertRequest,
    SKU_PATTERN,
    StockAdjustmentRequest,
)


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.db_pool = await create_db_pool()
    try:
        yield
    finally:
        await app.state.db_pool.close()


app = FastAPI(title="inventory-api", version="1.0.0", lifespan=lifespan)


def get_pool(request: Request) -> asyncpg.Pool:
    return request.app.state.db_pool


@app.get("/healthz")
async def healthz() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/readyz")
async def readyz(request: Request) -> dict[str, str]:
    pool = get_pool(request)
    try:
        async with pool.acquire() as conn:
            await conn.fetchval("SELECT 1")
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database unavailable",
        ) from exc
    return {"status": "ready"}


@app.put("/items", response_model=ItemResponse)
async def upsert_item(payload: ItemUpsertRequest, request: Request) -> ItemResponse:
    pool = get_pool(request)
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            """
            INSERT INTO inventory_items (sku, name, quantity, unit_price_cents)
            VALUES ($1, $2, $3, $4)
            ON CONFLICT (sku) DO UPDATE
            SET name = EXCLUDED.name,
                quantity = EXCLUDED.quantity,
                unit_price_cents = EXCLUDED.unit_price_cents,
                updated_at = NOW()
            RETURNING sku, name, quantity, unit_price_cents, updated_at
            """,
            payload.sku,
            payload.name,
            payload.quantity,
            payload.unit_price_cents,
        )
    return ItemResponse(**dict(row))


@app.get("/items/{sku}", response_model=ItemResponse)
async def get_item(
    sku: Annotated[str, Path(pattern=SKU_PATTERN)],
    request: Request,
) -> ItemResponse:
    pool = get_pool(request)
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            """
            SELECT sku, name, quantity, unit_price_cents, updated_at
            FROM inventory_items
            WHERE sku = $1
            """,
            sku,
        )
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Item not found")
    return ItemResponse(**dict(row))


@app.post("/items/{sku}/reserve", response_model=ItemResponse)
async def reserve_stock(
    sku: Annotated[str, Path(pattern=SKU_PATTERN)],
    payload: StockAdjustmentRequest,
    request: Request,
) -> ItemResponse:
    pool = get_pool(request)
    async with pool.acquire() as conn:
        async with conn.transaction():
            existing = await conn.fetchrow(
                "SELECT sku FROM inventory_items WHERE sku = $1 FOR UPDATE",
                sku,
            )
            if existing is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="Item not found",
                )

            updated = await conn.fetchrow(
                """
                UPDATE inventory_items
                SET quantity = quantity - $1,
                    updated_at = NOW()
                WHERE sku = $2 AND quantity >= $1
                RETURNING sku, name, quantity, unit_price_cents, updated_at
                """,
                payload.quantity,
                sku,
            )
            if updated is None:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="Insufficient inventory",
                )
    return ItemResponse(**dict(updated))


@app.post("/items/{sku}/release", response_model=ItemResponse)
async def release_stock(
    sku: Annotated[str, Path(pattern=SKU_PATTERN)],
    payload: StockAdjustmentRequest,
    request: Request,
) -> ItemResponse:
    pool = get_pool(request)
    async with pool.acquire() as conn:
        updated = await conn.fetchrow(
            """
            UPDATE inventory_items
            SET quantity = quantity + $1,
                updated_at = NOW()
            WHERE sku = $2
            RETURNING sku, name, quantity, unit_price_cents, updated_at
            """,
            payload.quantity,
            sku,
        )
    if updated is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Item not found")
    return ItemResponse(**dict(updated))
