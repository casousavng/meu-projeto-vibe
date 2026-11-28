import logging
import os
from contextlib import asynccontextmanager
from datetime import datetime

import httpx
import psycopg
from fastapi import FastAPI, HTTPException, Request
from psycopg.conninfo import make_conninfo
from psycopg_pool import ConnectionPool
from pydantic import BaseModel, Field

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("orders-api")


def _db_conninfo() -> str:
    # All values come from the environment (ConfigMap + Secret). No defaults for credentials.
    return make_conninfo(
        host=os.environ["DB_HOST"],
        port=int(os.environ.get("DB_PORT", "5432")),
        dbname=os.environ["DB_NAME"],
        user=os.environ["DB_USER"],
        password=os.environ["DB_PASSWORD"],
        sslmode=os.environ.get("DB_SSLMODE", "require"),
        connect_timeout=5,
    )


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.inventory_url = os.environ["INVENTORY_BASE_URL"].rstrip("/")
    app.state.http = httpx.Client(timeout=httpx.Timeout(3.0, connect=2.0))
    app.state.pool = ConnectionPool(
        _db_conninfo(), min_size=1, max_size=10, timeout=5, open=True
    )
    try:
        yield
    finally:
        app.state.pool.close()
        app.state.http.close()


app = FastAPI(title="orders-api", lifespan=lifespan)


class OrderIn(BaseModel):
    sku: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")
    quantity: int = Field(gt=0, le=100)


class OrderOut(BaseModel):
    id: int
    sku: str
    quantity: int
    status: str
    created_at: datetime


def _row_to_order(row) -> OrderOut:
    return OrderOut(
        id=row[0], sku=row[1], quantity=row[2], status=row[3], created_at=row[4]
    )


def _release_reservation(state, body: OrderIn) -> None:
    """Compensating action: return reserved stock if the order could not be stored."""
    try:
        state.http.post(
            f"{state.inventory_url}/release",
            json={"sku": body.sku, "quantity": body.quantity},
        )
    except httpx.HTTPError:
        log.error("compensation failed for sku=%s quantity=%s", body.sku, body.quantity)


@app.get("/healthz")
def healthz():
    return {"status": "ok"}


@app.get("/readyz")
def readyz(request: Request):
    try:
        with request.app.state.pool.connection() as conn:
            conn.execute("SELECT 1").fetchone()
    except psycopg.Error:
        raise HTTPException(status_code=503, detail="database unavailable")
    return {"status": "ready"}


@app.post("/orders", response_model=OrderOut, status_code=201)
def create_order(body: OrderIn, request: Request):
    state = request.app.state

    try:
        r = state.http.post(
            f"{state.inventory_url}/reserve",
            json={"sku": body.sku, "quantity": body.quantity},
        )
    except httpx.HTTPError:
        log.warning("inventory-api unreachable")
        raise HTTPException(status_code=503, detail="inventory unavailable")

    if r.status_code == 409:
        raise HTTPException(status_code=409, detail="insufficient stock")
    if r.status_code != 200:
        raise HTTPException(status_code=502, detail="inventory returned unexpected status")

    try:
        with state.pool.connection() as conn:
            row = conn.execute(
                "INSERT INTO orders (sku, quantity, status) VALUES (%s, %s, %s) "
                "RETURNING id, sku, quantity, status, created_at",
                (body.sku, body.quantity, "CONFIRMED"),
            ).fetchone()
    except psycopg.Error:
        log.exception("failed to persist order; releasing reservation")
        _release_reservation(state, body)
        raise HTTPException(status_code=500, detail="failed to persist order")

    return _row_to_order(row)


@app.get("/orders/{order_id}", response_model=OrderOut)
def get_order(order_id: int, request: Request):
    with request.app.state.pool.connection() as conn:
        row = conn.execute(
            "SELECT id, sku, quantity, status, created_at FROM orders WHERE id = %s",
            (order_id,),
        ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="order not found")
    return _row_to_order(row)
