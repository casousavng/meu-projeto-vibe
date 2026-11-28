from contextlib import asynccontextmanager
from fastapi import FastAPI, HTTPException, status
from pydantic import BaseModel, Field

from app.db import db


@asynccontextmanager
async def lifespan(_: FastAPI):
    await db.connect()
    try:
        yield
    finally:
        await db.disconnect()


app = FastAPI(title="Inventory API", version="1.0.0", lifespan=lifespan)


class ItemUpsertRequest(BaseModel):
    sku: str = Field(..., min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")
    name: str = Field(..., min_length=1, max_length=200)
    available_qty: int = Field(..., ge=0)


class ReservationRequest(BaseModel):
    sku: str = Field(..., min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")
    quantity: int = Field(..., gt=0, le=10000)


@app.get("/healthz")
async def healthz():
    pool = db.get_pool()
    try:
        async with pool.acquire() as conn:
            await conn.fetchval("SELECT 1")
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database unavailable",
        ) from exc
    return {"status": "ok"}


@app.post("/items", status_code=status.HTTP_201_CREATED)
async def upsert_item(payload: ItemUpsertRequest):
    pool = db.get_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            """
            INSERT INTO inventory (sku, name, available_qty)
            VALUES ($1, $2, $3)
            ON CONFLICT (sku)
            DO UPDATE SET
                name = EXCLUDED.name,
                available_qty = EXCLUDED.available_qty,
                updated_at = NOW()
            RETURNING sku, name, available_qty
            """,
            payload.sku,
            payload.name,
            payload.available_qty,
        )
    return dict(row)


@app.get("/items/{sku}")
async def get_item(sku: str):
    pool = db.get_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT sku, name, available_qty FROM inventory WHERE sku = $1",
            sku,
        )
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Item not found")
    return dict(row)


@app.post("/reservations")
async def reserve_stock(payload: ReservationRequest):
    pool = db.get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            updated = await conn.fetchrow(
                """
                UPDATE inventory
                SET available_qty = available_qty - $2,
                    updated_at = NOW()
                WHERE sku = $1 AND available_qty >= $2
                RETURNING sku, available_qty
                """,
                payload.sku,
                payload.quantity,
            )
            if updated is not None:
                return {
                    "sku": updated["sku"],
                    "reserved_qty": payload.quantity,
                    "remaining_qty": updated["available_qty"],
                }

            exists = await conn.fetchval(
                "SELECT 1 FROM inventory WHERE sku = $1",
                payload.sku,
            )
            if exists is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="Item not found",
                )
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Insufficient inventory",
            )
