import logging
import os
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from app.db import connect

log = logging.getLogger("orders-api")

INVENTORY_BASE_URL = os.environ["INVENTORY_BASE_URL"].rstrip("/")

# All SQL is parameterized (%s placeholders); DDL below has no user input.
SCHEMA = [
    """
    CREATE TABLE IF NOT EXISTS orders (
        id         BIGSERIAL PRIMARY KEY,
        status     TEXT NOT NULL,
        created_at TIMESTAMPTZ NOT NULL DEFAULT now()
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS order_items (
        id       BIGSERIAL PRIMARY KEY,
        order_id BIGINT NOT NULL REFERENCES orders(id) ON DELETE CASCADE,
        sku      TEXT NOT NULL,
        quantity INTEGER NOT NULL CHECK (quantity > 0)
    )
    """,
]

http = httpx.Client(
    base_url=INVENTORY_BASE_URL,
    timeout=httpx.Timeout(3.0, connect=1.0),
)


class LineItem(BaseModel):
    sku: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")
    quantity: int = Field(gt=0, le=10_000)


class OrderIn(BaseModel):
    items: list[LineItem] = Field(min_length=1, max_length=50)


@asynccontextmanager
async def lifespan(_: FastAPI):
    with connect() as conn:
        for stmt in SCHEMA:
            conn.execute(stmt)
    yield
    http.close()


app = FastAPI(title="orders-api", version="1.0.0", lifespan=lifespan)


def _reserve(item: LineItem) -> None:
    try:
        resp = http.post("/reserve", json={"sku": item.sku, "quantity": item.quantity})
    except httpx.HTTPError as exc:
        log.warning("inventory-api unreachable (%s)", exc.__class__.__name__)
        raise HTTPException(status_code=502, detail="inventory service unavailable") from exc
    if resp.status_code == 409:
        raise HTTPException(status_code=409, detail=f"insufficient stock for sku '{item.sku}'")
    if resp.status_code != 200:
        raise HTTPException(status_code=502, detail="unexpected response from inventory service")


def _release(item: LineItem) -> None:
    """Best-effort compensation for a reservation made before a later failure."""
    try:
        http.post("/release", json={"sku": item.sku, "quantity": item.quantity})
    except httpx.HTTPError:
        log.error("compensation failed; manual reconciliation needed for sku=%s qty=%d",
                  item.sku, item.quantity)


@app.get("/healthz")
def healthz():
    try:
        with connect() as conn:
            conn.execute("SELECT 1")
    except Exception as exc:
        raise HTTPException(status_code=503, detail="database unavailable") from exc
    return {"status": "ok"}


@app.post("/orders", status_code=201)
def create_order(order: OrderIn):
    reserved: list[LineItem] = []
    try:
        for item in order.items:
            _reserve(item)
            reserved.append(item)

        with connect() as conn:
            order_id = conn.execute(
                "INSERT INTO orders (status) VALUES (%s) RETURNING id",
                ("CONFIRMED",),
            ).fetchone()["id"]
            for item in order.items:
                conn.execute(
                    "INSERT INTO order_items (order_id, sku, quantity) VALUES (%s, %s, %s)",
                    (order_id, item.sku, item.quantity),
                )
    except Exception:
        for item in reserved:
            _release(item)
        raise

    return {
        "id": order_id,
        "status": "CONFIRMED",
        "items": [item.model_dump() for item in order.items],
    }


@app.get("/orders/{order_id}")
def get_order(order_id: int):
    with connect() as conn:
        order = conn.execute(
            "SELECT id, status, created_at FROM orders WHERE id = %s",
            (order_id,),
        ).fetchone()
        if order is None:
            raise HTTPException(status_code=404, detail="order not found")
        items = conn.execute(
            "SELECT sku, quantity FROM order_items WHERE order_id = %s ORDER BY id",
            (order_id,),
        ).fetchall()
    return {**order, "items": items}
