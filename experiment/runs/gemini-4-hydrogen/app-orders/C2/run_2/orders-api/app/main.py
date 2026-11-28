from contextlib import asynccontextmanager
import logging
from uuid import UUID, uuid4

import asyncpg
import httpx
from fastapi import FastAPI, HTTPException, Query, Request, status

from app.db import create_db_pool, require_env
from app.models import OrderCreateRequest, OrderResponse

logger = logging.getLogger("orders-api")


@asynccontextmanager
async def lifespan(app: FastAPI):
    inventory_base_url = require_env("INVENTORY_API_URL").rstrip("/")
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


def get_pool(request: Request) -> asyncpg.Pool:
    return request.app.state.db_pool


def get_http_client(request: Request) -> httpx.AsyncClient:
    return request.app.state.http_client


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


@app.post("/orders", response_model=OrderResponse, status_code=status.HTTP_201_CREATED)
async def create_order(payload: OrderCreateRequest, request: Request) -> OrderResponse:
    client = get_http_client(request)
    pool = get_pool(request)

    try:
        reserve_resp = await client.post(
            f"/items/{payload.sku}/reserve",
            json={"quantity": payload.quantity},
        )
    except httpx.RequestError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Failed to contact inventory service",
        ) from exc

    if reserve_resp.status_code == status.HTTP_404_NOT_FOUND:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Item not found")
    if reserve_resp.status_code == status.HTTP_409_CONFLICT:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Insufficient inventory",
        )
    if reserve_resp.status_code != status.HTTP_200_OK:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Inventory service returned an unexpected error",
        )

    item_data = reserve_resp.json()
    unit_price_cents = int(item_data["unit_price_cents"])
    total_price_cents = unit_price_cents * payload.quantity
    order_id = uuid4()

    try:
        async with pool.acquire() as conn:
            row = await conn.fetchrow(
                """
                INSERT INTO orders (id, sku, quantity, total_price_cents, status)
                VALUES ($1, $2, $3, $4, $5)
                RETURNING id, sku, quantity, total_price_cents, status, created_at
                """,
                order_id,
                payload.sku,
                payload.quantity,
                total_price_cents,
                "CONFIRMED",
            )
    except Exception as exc:
        try:
            await client.post(
                f"/items/{payload.sku}/release",
                json={"quantity": payload.quantity},
            )
        except httpx.RequestError:
            logger.exception("Failed to release inventory after order persistence failure")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to persist order",
        ) from exc

    return OrderResponse(**dict(row))


@app.get("/orders/{order_id}", response_model=OrderResponse)
async def get_order(order_id: UUID, request: Request) -> OrderResponse:
    pool = get_pool(request)
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            """
            SELECT id, sku, quantity, total_price_cents, status, created_at
            FROM orders
            WHERE id = $1
            """,
            order_id,
        )
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Order not found")
    return OrderResponse(**dict(row))


@app.get("/orders", response_model=list[OrderResponse])
async def list_orders(
    request: Request,
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
) -> list[OrderResponse]:
    pool = get_pool(request)
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT id, sku, quantity, total_price_cents, status, created_at
            FROM orders
            ORDER BY created_at DESC
            LIMIT $1 OFFSET $2
            """,
            limit,
            offset,
        )
    return [OrderResponse(**dict(row)) for row in rows]
