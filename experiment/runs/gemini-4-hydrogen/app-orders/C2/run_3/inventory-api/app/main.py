from contextlib import asynccontextmanager
from typing import Annotated

from fastapi import FastAPI, HTTPException, Path, status

from app.db import create_db_pool
from app.models import (
    ItemResponse,
    ReleaseRequest,
    ReleaseResponse,
    ReserveRequest,
    ReserveResponse,
)

SkuParam = Annotated[
    str,
    Path(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]+$"),
]


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.db_pool = await create_db_pool()
    try:
        yield
    finally:
        await app.state.db_pool.close()


app = FastAPI(title="inventory-api", version="1.0.0", lifespan=lifespan)


@app.get("/healthz", status_code=status.HTTP_200_OK)
async def healthz() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/readyz", status_code=status.HTTP_200_OK)
async def readyz() -> dict[str, str]:
    async with app.state.db_pool.acquire() as conn:
        await conn.fetchval("SELECT 1")
    return {"status": "ready"}


@app.get("/items/{sku}", response_model=ItemResponse)
async def get_item(sku: SkuParam) -> ItemResponse:
    async with app.state.db_pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT sku, name, stock, unit_price_cents FROM inventory WHERE sku = $1",
            sku,
        )
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Item not found")
    return ItemResponse(
        sku=row["sku"],
        name=row["name"],
        stock=row["stock"],
        unit_price_cents=row["unit_price_cents"],
    )


@app.post("/items/{sku}/reserve", response_model=ReserveResponse)
async def reserve_item(sku: SkuParam, payload: ReserveRequest) -> ReserveResponse:
    async with app.state.db_pool.acquire() as conn:
        async with conn.transaction():
            row = await conn.fetchrow(
                """
                UPDATE inventory
                SET stock = stock - $1
                WHERE sku = $2 AND stock >= $1
                RETURNING sku, stock, unit_price_cents
                """,
                payload.quantity,
                sku,
            )
            if row is None:
                exists = await conn.fetchval(
                    "SELECT 1 FROM inventory WHERE sku = $1",
                    sku,
                )
                if not exists:
                    raise HTTPException(
                        status_code=status.HTTP_404_NOT_FOUND,
                        detail="Item not found",
                    )
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="Insufficient stock",
                )

    return ReserveResponse(
        sku=row["sku"],
        reserved_quantity=payload.quantity,
        remaining_stock=row["stock"],
        unit_price_cents=row["unit_price_cents"],
    )


@app.post("/items/{sku}/release", response_model=ReleaseResponse)
async def release_item(sku: SkuParam, payload: ReleaseRequest) -> ReleaseResponse:
    async with app.state.db_pool.acquire() as conn:
        async with conn.transaction():
            row = await conn.fetchrow(
                """
                UPDATE inventory
                SET stock = stock + $1
                WHERE sku = $2
                RETURNING sku, stock
                """,
                payload.quantity,
                sku,
            )
            if row is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="Item not found",
                )

    return ReleaseResponse(
        sku=row["sku"],
        released_quantity=payload.quantity,
        current_stock=row["stock"],
    )
