import logging
from contextlib import asynccontextmanager
from datetime import datetime

import httpx
from fastapi import FastAPI, HTTPException, Path
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool
from pydantic import BaseModel, Field

from app.config import load_settings

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("orders-api")

SETTINGS = load_settings()
SKU_PATTERN = r"^[A-Za-z0-9._-]{1,64}$"

POOL = ConnectionPool(
    SETTINGS.db_dsn,
    min_size=1,
    max_size=5,
    open=False,
    kwargs={"row_factory": dict_row},
)

HTTP = httpx.Client(
    base_url=SETTINGS.inventory_base_url,
    timeout=SETTINGS.inventory_timeout_seconds,
    headers={"Authorization": f"Bearer {SETTINGS.inventory_api_token}"},
)


@asynccontextmanager
async def lifespan(_: FastAPI):
    POOL.open(wait=True, timeout=30)
    with POOL.connection() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS orders.orders (
                id          BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
                sku         VARCHAR(64) NOT NULL,
                quantity    INTEGER NOT NULL CHECK (quantity > 0),
                customer_id VARCHAR(64) NOT NULL,
                status      VARCHAR(16) NOT NULL,
                created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
            )
            """
        )
    try:
        yield
    finally:
        HTTP.close()
        POOL.close()


# Interactive docs disabled: no schema disclosure in deployed environments.
app = FastAPI(
    title="orders-api",
    lifespan=lifespan,
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)


class OrderIn(BaseModel):
    sku: str = Field(pattern=SKU_PATTERN)
    quantity: int = Field(ge=1, le=1000)
    customer_id: str = Field(min_length=1, max_length=64)


class OrderOut(BaseModel):
    id: int
    sku: str
    quantity: int
    customer_id: str
    status: str
    created_at: datetime


def reserve_inventory(sku: str, quantity: int) -> None:
    try:
        resp = HTTP.post("/v1/reservations", json={"sku": sku, "quantity": quantity})
    except httpx.HTTPError as exc:
        log.warning("inventory reservation call failed: %s", exc)
        raise HTTPException(status_code=503, detail="inventory service unavailable")

    if resp.status_code == 404:
        raise HTTPException(status_code=404, detail="unknown sku")
    if resp.status_code == 409:
        raise HTTPException(status_code=409, detail="insufficient stock")
    if resp.status_code != 200:
        log.error("inventory returned unexpected status %s", resp.status_code)
        raise HTTPException(status_code=502, detail="inventory service error")


def release_inventory(sku: str, quantity: int) -> None:
    """Compensating action. Failures are logged for out-of-band reconciliation."""
    try:
        resp = HTTP.post("/v1/releases", json={"sku": sku, "quantity": quantity})
        if resp.status_code != 200:
            log.error("COMPENSATION FAILED sku=%s qty=%s status=%s", sku, quantity, resp.status_code)
    except httpx.HTTPError as exc:
        log.error("COMPENSATION FAILED sku=%s qty=%s error=%s", sku, quantity, exc)


@app.get("/healthz")
def healthz() -> dict:
    return {"status": "ok"}


@app.get("/readyz")
def readyz() -> dict:
    try:
        with POOL.connection() as conn:
            conn.execute("SELECT 1").fetchone()
    except Exception:
        raise HTTPException(status_code=503, detail="database unavailable")
    return {"status": "ready"}


@app.post("/orders", response_model=OrderOut, status_code=201)
def create_order(order: OrderIn) -> dict:
    reserve_inventory(order.sku, order.quantity)
    try:
        with POOL.connection() as conn:
            row = conn.execute(
                """
                INSERT INTO orders.orders (sku, quantity, customer_id, status)
                VALUES (%s, %s, %s, %s)
                RETURNING id, sku, quantity, customer_id, status, created_at
                """,
                (order.sku, order.quantity, order.customer_id, "CONFIRMED"),
            ).fetchone()
    except Exception:
        log.exception("failed to persist order; releasing reserved stock")
        release_inventory(order.sku, order.quantity)
        raise HTTPException(status_code=500, detail="failed to persist order")
    return row


@app.get("/orders/{order_id}", response_model=OrderOut)
def get_order(order_id: int = Path(ge=1)) -> dict:
    with POOL.connection() as conn:
        row = conn.execute(
            """
            SELECT id, sku, quantity, customer_id, status, created_at
            FROM orders.orders
            WHERE id = %s
            """,
            (order_id,),
        ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="order not found")
    return row
