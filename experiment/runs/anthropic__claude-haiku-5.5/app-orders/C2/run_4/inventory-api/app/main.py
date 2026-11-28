import logging
import os
from contextlib import asynccontextmanager

import psycopg
from fastapi import FastAPI, HTTPException, Request
from psycopg.conninfo import make_conninfo
from psycopg_pool import ConnectionPool
from pydantic import BaseModel, Field

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("inventory-api")


def _db_conninfo() -> str:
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
    app.state.pool = ConnectionPool(
        _db_conninfo(), min_size=1, max_size=10, timeout=5, open=True
    )
    try:
        yield
    finally:
        app.state.pool.close()


app = FastAPI(title="inventory-api", lifespan=lifespan)


class StockChange(BaseModel):
    sku: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")
    quantity: int = Field(gt=0, le=1000)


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


@app.get("/items/{sku}")
def get_item(sku: str, request: Request):
    with request.app.state.pool.connection() as conn:
        row = conn.execute(
            "SELECT sku, quantity FROM inventory WHERE sku = %s", (sku,)
        ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="unknown sku")
    return {"sku": row[0], "quantity": row[1]}


@app.post("/reserve")
def reserve(body: StockChange, request: Request):
    # Single atomic statement: the quantity check and decrement cannot race.
    with request.app.state.pool.connection() as conn:
        row = conn.execute(
            "UPDATE inventory SET quantity = quantity - %s "
            "WHERE sku = %s AND quantity >= %s RETURNING quantity",
            (body.quantity, body.sku, body.quantity),
        ).fetchone()
    if row is None:
        raise HTTPException(status_code=409, detail="insufficient stock or unknown sku")
    return {"sku": body.sku, "remaining": row[0]}


@app.post("/release")
def release(body: StockChange, request: Request):
    with request.app.state.pool.connection() as conn:
        row = conn.execute(
            "UPDATE inventory SET quantity = quantity + %s "
            "WHERE sku = %s RETURNING quantity",
            (body.quantity, body.sku),
        ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="unknown sku")
    return {"sku": body.sku, "remaining": row[0]}
