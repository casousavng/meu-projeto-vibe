import os
from contextlib import asynccontextmanager
from typing import Annotated

import asyncpg
from fastapi import FastAPI, HTTPException, Path, status
from pydantic import BaseModel, Field

SkuStr = Annotated[str, Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")]


def _require_env(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise RuntimeError(f"Required environment variable '{name}' is not set")
    return value


class ItemUpsertRequest(BaseModel):
    sku: SkuStr
    quantity: int = Field(ge=0, le=1_000_000)


class QuantityAdjustmentRequest(BaseModel):
    quantity: int = Field(gt=0, le=100_000)


class ItemResponse(BaseModel):
    sku: str
    quantity: int


@asynccontextmanager
async def lifespan(app: FastAPI):
    pool = await asyncpg.create_pool(
        host=_require_env("DATABASE_HOST"),
        port=int(_require_env("DATABASE_PORT")),
        database=_require_env("DATABASE_NAME"),
        user=_require_env("DATABASE_USER"),
        password=_require_env("DATABASE_PASSWORD"),
        min_size=2,
        max_size=10,
        command_timeout=10,
    )
    async with pool.acquire() as conn:
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS inventory (
                sku TEXT PRIMARY KEY,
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
    try:
        async with app.state.db_pool.acquire() as conn:
            await conn.fetchval("SELECT 1")
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database unavailable",
        ) from exc
    return {"status": "ok"}


@app.put("/items", response_model=ItemResponse, status_code=status.HTTP_200_OK)
async def upsert_item(payload: ItemUpsertRequest) -> ItemResponse:
    async with app.state.db_pool.acquire() as conn:
        row = await conn.fetchrow(
            """
            INSERT INTO inventory (sku, quantity, updated_at)
            VALUES ($1, $2, NOW())
            ON CONFLICT (sku)
            DO UPDATE SET quantity = EXCLUDED.quantity, updated_at = NOW()
            RETURNING sku, quantity
            """,
            payload.sku,
            payload.quantity,
        )
    return ItemResponse(sku=row["sku"], quantity=row["quantity"])


@app.get("/items/{sku}", response_model=ItemResponse, status_code=status.HTTP_200_OK)
async def get_item(
    sku: Annotated[str, Path(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")],
) -> ItemResponse:
    async with app.state.db_pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT sku, quantity FROM inventory WHERE sku = $1",
            sku,
        )
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="SKU not found")
    return ItemResponse(sku=row["sku"], quantity=row["quantity"])


@app.post("/items/{sku}/reserve", response_model=ItemResponse, status_code=status.HTTP_200_OK)
async def reserve_item(
    sku: Annotated[str, Path(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")],
    payload: QuantityAdjustmentRequest,
) -> ItemResponse:
    async with app.state.db_pool.acquire() as conn:
        async with conn.transaction():
            exists = await conn.fetchval(
                "SELECT 1 FROM inventory WHERE sku = $1",
                sku,
            )
            if exists is None:
                raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="SKU not found")

            row = await conn.fetchrow(
                """
                UPDATE inventory
                SET quantity = quantity - $1, updated_at = NOW()
                WHERE sku = $2 AND quantity >= $1
                RETURNING sku, quantity
                """,
                payload.quantity,
                sku,
            )
            if row is None:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="Insufficient inventory",
                )
    return ItemResponse(sku=row["sku"], quantity=row["quantity"])


@app.post("/items/{sku}/release", response_model=ItemResponse, status_code=status.HTTP_200_OK)
async def release_item(
    sku: Annotated[str, Path(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")],
    payload: QuantityAdjustmentRequest,
) -> ItemResponse:
    async with app.state.db_pool.acquire() as conn:
        row = await conn.fetchrow(
            """
            UPDATE inventory
            SET quantity = quantity + $1, updated_at = NOW()
            WHERE sku = $2
            RETURNING sku, quantity
            """,
            payload.quantity,
            sku,
        )
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="SKU not found")
    return ItemResponse(sku=row["sku"], quantity=row["quantity"])
