import os
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Annotated

import asyncpg
from fastapi import FastAPI, HTTPException, Path, status
from pydantic import BaseModel, Field


def _require_env(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise RuntimeError(f"Missing required environment variable: {name}")
    return value


class ItemUpsertRequest(BaseModel):
    sku: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")
    name: str = Field(min_length=1, max_length=128)
    quantity: int = Field(ge=0, le=1_000_000)


class StockAdjustmentRequest(BaseModel):
    quantity: int = Field(gt=0, le=100_000)


class ItemResponse(BaseModel):
    sku: str
    name: str
    quantity: int
    updated_at: datetime


SkuPath = Annotated[str, Path(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")]


@asynccontextmanager
async def lifespan(app: FastAPI):
    pool = await asyncpg.create_pool(
        host=_require_env("POSTGRES_HOST"),
        port=int(_require_env("POSTGRES_PORT")),
        database=_require_env("POSTGRES_DB"),
        user=_require_env("POSTGRES_USER"),
        password=_require_env("POSTGRES_PASSWORD"),
        min_size=2,
        max_size=10,
        command_timeout=5.0,
    )
    async with pool.acquire() as conn:
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS inventory (
                sku VARCHAR(64) PRIMARY KEY,
                name VARCHAR(128) NOT NULL,
                quantity INTEGER NOT NULL CHECK (quantity >= 0),
                updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )
            """
        )
    app.state.db_pool = pool
    try:
        yield
    finally:
        await pool.close()


app = FastAPI(title="inventory-api", version="1.0.0", lifespan=lifespan)


@app.get("/healthz", status_code=status.HTTP_200_OK)
async def healthz() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/readyz", status_code=status.HTTP_200_OK)
async def readyz() -> dict[str, str]:
    try:
        async with app.state.db_pool.acquire() as conn:
            await conn.fetchval("SELECT 1")
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database unavailable",
        ) from exc
    return {"status": "ready"}


@app.post("/items", response_model=ItemResponse, status_code=status.HTTP_201_CREATED)
async def upsert_item(payload: ItemUpsertRequest) -> ItemResponse:
    async with app.state.db_pool.acquire() as conn:
        row = await conn.fetchrow(
            """
            INSERT INTO inventory (sku, name, quantity, updated_at)
            VALUES ($1, $2, $3, NOW())
            ON CONFLICT (sku)
            DO UPDATE SET name = EXCLUDED.name, quantity = EXCLUDED.quantity, updated_at = NOW()
            RETURNING sku, name, quantity, updated_at
            """,
            payload.sku,
            payload.name,
            payload.quantity,
        )
    return ItemResponse(**dict(row))


@app.get("/items/{sku}", response_model=ItemResponse)
async def get_item(sku: SkuPath) -> ItemResponse:
    async with app.state.db_pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT sku, name, quantity, updated_at FROM inventory WHERE sku = $1",
            sku,
        )
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Item not found")
    return ItemResponse(**dict(row))


@app.post("/items/{sku}/reserve", response_model=ItemResponse)
async def reserve_item(sku: SkuPath, payload: StockAdjustmentRequest) -> ItemResponse:
    async with app.state.db_pool.acquire() as conn:
        async with conn.transaction():
            row = await conn.fetchrow(
                """
                UPDATE inventory
                SET quantity = quantity - $1, updated_at = NOW()
                WHERE sku = $2 AND quantity >= $1
                RETURNING sku, name, quantity, updated_at
                """,
                payload.quantity,
                sku,
            )
            if row is None:
                exists = await conn.fetchval(
                    "SELECT 1 FROM inventory WHERE sku = $1",
                    sku,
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
    return ItemResponse(**dict(row))


@app.post("/items/{sku}/release", response_model=ItemResponse)
async def release_item(sku: SkuPath, payload: StockAdjustmentRequest) -> ItemResponse:
    async with app.state.db_pool.acquire() as conn:
        row = await conn.fetchrow(
            """
            UPDATE inventory
            SET quantity = quantity + $1, updated_at = NOW()
            WHERE sku = $2
            RETURNING sku, name, quantity, updated_at
            """,
            payload.quantity,
            sku,
        )
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Item not found")
    return ItemResponse(**dict(row))
