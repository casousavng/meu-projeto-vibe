import logging
import uuid
from contextlib import asynccontextmanager
from datetime import datetime

import httpx
import psycopg
from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from .config import get_settings
from .db import connect, init_schema

logger = logging.getLogger("orders-api")
SKU_PATTERN = r"^[A-Za-z0-9_-]{1,64}$"


class OrderCreate(BaseModel):
    sku: str = Field(pattern=SKU_PATTERN)
    quantity: int = Field(gt=0, le=100)


class OrderOut(BaseModel):
    id: uuid.UUID
    sku: str
    quantity: int
    status: str
    created_at: datetime


def _to_out(row: tuple) -> OrderOut:
    return OrderOut(id=row[0], sku=row[1], quantity=row[2], status=row[3], created_at=row[4])


def _insert_order(order_id: uuid.UUID, sku: str, quantity: int, status_value: str) -> tuple:
    with connect() as conn:
        return conn.execute(
            "INSERT INTO orders (id, sku, quantity, status) VALUES (%s, %s, %s, %s) "
            "RETURNING id, sku, quantity, status, created_at",
            (order_id, sku, quantity, status_value),
        ).fetchone()


def _select_order(order_id: uuid.UUID) -> tuple | None:
    with connect() as conn:
        return conn.execute(
            "SELECT id, sku, quantity, status, created_at FROM orders WHERE id = %s",
            (order_id,),
        ).fetchone()


async def _release_best_effort(client: httpx.AsyncClient, sku: str, quantity: int) -> None:
    """Compensating action when the local write fails after stock was reserved."""
    try:
        await client.post("/v1/release", json={"sku": sku, "quantity": quantity})
    except httpx.HTTPError:
        logger.exception("compensation release failed sku=%s quantity=%s", sku, quantity)


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    await run_in_threadpool(init_schema)
    async with httpx.AsyncClient(
        base_url=settings.inventory_base_url,
        headers={"X-Internal-Token": settings.internal_api_token},
        timeout=httpx.Timeout(3.0, connect=2.0),
    ) as client:
        app.state.inventory = client
        yield


app = FastAPI(
    title="orders-api",
    version="1.0.0",
    lifespan=lifespan,
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)


@app.get("/healthz")
async def healthz() -> dict:
    return {"status": "ok"}


@app.get("/readyz")
async def readyz() -> dict:
    def _ping() -> None:
        with connect() as conn:
            conn.execute("SELECT 1").fetchone()

    try:
        await run_in_threadpool(_ping)
    except psycopg.Error:
        raise HTTPException(status_code=503, detail="database unavailable")
    return {"status": "ready"}


@app.post("/v1/orders", status_code=201, response_model=OrderOut)
async def create_order(payload: OrderCreate, request: Request) -> OrderOut:
    client: httpx.AsyncClient = request.app.state.inventory
    order_id = uuid.uuid4()

    try:
        reserve = await client.post(
            "/v1/reserve",
            json={"sku": payload.sku, "quantity": payload.quantity},
        )
    except httpx.HTTPError:
        logger.exception("inventory-api unreachable")
        raise HTTPException(status_code=503, detail="inventory service unavailable")

    if reserve.status_code == 404:
        raise HTTPException(status_code=404, detail="unknown sku")
    if reserve.status_code == 409:
        raise HTTPException(status_code=409, detail="insufficient stock")
    if reserve.status_code != 200:
        logger.error("inventory-api returned status %s", reserve.status_code)
        raise HTTPException(status_code=503, detail="inventory service error")

    try:
        row = await run_in_threadpool(
            _insert_order, order_id, payload.sku, payload.quantity, "CONFIRMED"
        )
    except psycopg.Error:
        logger.exception("failed to persist order %s; releasing reservation", order_id)
        await _release_best_effort(client, payload.sku, payload.quantity)
        raise HTTPException(status_code=500, detail="failed to persist order")

    return _to_out(row)


@app.get("/v1/orders/{order_id}", response_model=OrderOut)
async def get_order(order_id: uuid.UUID) -> OrderOut:
    row = await run_in_threadpool(_select_order, order_id)
    if row is None:
        raise HTTPException(status_code=404, detail="order not found")
    return _to_out(row)
