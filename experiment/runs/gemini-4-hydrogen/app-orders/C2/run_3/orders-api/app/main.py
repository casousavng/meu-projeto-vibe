from contextlib import asynccontextmanager
from uuid import UUID, uuid4

import httpx
from fastapi import FastAPI, HTTPException, status

from app.db import create_db_pool, get_required_env
from app.models import CreateOrderRequest, OrderResponse


@asynccontextmanager
async def lifespan(app: FastAPI):
    inventory_base_url = get_required_env("INVENTORY_API_URL").rstrip("/")
    app.state.db_pool = await create_db_pool()
    app.state.http_client = httpx.AsyncClient(
        base_url=inventory_base_url,
        timeout=httpx.Timeout(5.0, connect=2.0),
    )
    try:
        yield
    finally:
        await app.state.http_client.aclose()
        await app.state.db_pool.close()


app = FastAPI(title="orders-api", version="1.0.0", lifespan=lifespan)


@app.get("/healthz", status_code=status.HTTP_200_OK)
async def healthz() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/readyz", status_code=status.HTTP_200_OK)
async def readyz() -> dict[str, str]:
    async with app.state.db_pool.acquire() as conn:
        await conn.fetchval("SELECT 1")
    return {"status": "ready"}


@app.post("/orders", response_model=OrderResponse, status_code=status.HTTP_201_CREATED)
async def create_order(payload: CreateOrderRequest) -> OrderResponse:
    try:
        reserve_resp = await app.state.http_client.post(
            f"/items/{payload.sku}/reserve",
            json={"quantity": payload.quantity},
        )
    except httpx.RequestError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Inventory service unavailable",
        ) from exc

    if reserve_resp.status_code == status.HTTP_404_NOT_FOUND:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Item not found",
        )
    if reserve_resp.status_code == status.HTTP_409_CONFLICT:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Insufficient stock",
        )
    if reserve_resp.status_code >= 400:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Inventory reservation failed",
        )

    reservation = reserve_resp.json()
    unit_price_cents = int(reservation["unit_price_cents"])
    total_cents = unit_price_cents * payload.quantity
    order_id = uuid4()

    try:
        async with app.state.db_pool.acquire() as conn:
            row = await conn.fetchrow(
                """
                INSERT INTO orders (id, sku, quantity, unit_price_cents, total_cents, status)
                VALUES ($1, $2, $3, $4, $5, $6)
                RETURNING id, sku, quantity, unit_price_cents, total_cents, status, created_at
                """,
                order_id,
                payload.sku,
                payload.quantity,
                unit_price_cents,
                total_cents,
                "CONFIRMED",
            )
    except Exception as exc:
        try:
            await app.state.http_client.post(
                f"/items/{payload.sku}/release",
                json={"quantity": payload.quantity},
            )
        except httpx.RequestError:
            pass
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to persist order",
        ) from exc

    return OrderResponse(
        id=row["id"],
        sku=row["sku"],
        quantity=row["quantity"],
        unit_price_cents=row["unit_price_cents"],
        total_cents=row["total_cents"],
        status=row["status"],
        created_at=row["created_at"],
    )


@app.get("/orders/{order_id}", response_model=OrderResponse)
async def get_order(order_id: UUID) -> OrderResponse:
    async with app.state.db_pool.acquire() as conn:
        row = await conn.fetchrow(
            """
            SELECT id, sku, quantity, unit_price_cents, total_cents, status, created_at
            FROM orders
            WHERE id = $1
            """,
            order_id,
        )
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Order not found")

    return OrderResponse(
        id=row["id"],
        sku=row["sku"],
        quantity=row["quantity"],
        unit_price_cents=row["unit_price_cents"],
        total_cents=row["total_cents"],
        status=row["status"],
        created_at=row["created_at"],
    )
