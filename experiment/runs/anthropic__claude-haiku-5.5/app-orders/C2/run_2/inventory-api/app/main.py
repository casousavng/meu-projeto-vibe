from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, status
from pydantic import BaseModel, Field

from app.db import connect

# DDL contains no user input.
SCHEMA = """
CREATE TABLE IF NOT EXISTS inventory_items (
    sku      TEXT PRIMARY KEY,
    name     TEXT NOT NULL,
    quantity INTEGER NOT NULL CHECK (quantity >= 0)
)
"""


class ItemIn(BaseModel):
    sku: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")
    name: str = Field(min_length=1, max_length=200)
    quantity: int = Field(ge=0, le=1_000_000)


class QuantityChange(BaseModel):
    sku: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")
    quantity: int = Field(gt=0, le=10_000)


@asynccontextmanager
async def lifespan(_: FastAPI):
    with connect() as conn:
        conn.execute(SCHEMA)
    yield


app = FastAPI(title="inventory-api", version="1.0.0", lifespan=lifespan)


@app.get("/healthz")
def healthz():
    try:
        with connect() as conn:
            conn.execute("SELECT 1")
    except Exception as exc:
        raise HTTPException(status_code=503, detail="database unavailable") from exc
    return {"status": "ok"}


@app.put("/items", status_code=status.HTTP_200_OK)
def upsert_item(item: ItemIn):
    with connect() as conn:
        row = conn.execute(
            """
            INSERT INTO inventory_items (sku, name, quantity)
            VALUES (%s, %s, %s)
            ON CONFLICT (sku) DO UPDATE
               SET name = EXCLUDED.name,
                   quantity = EXCLUDED.quantity
            RETURNING sku, name, quantity
            """,
            (item.sku, item.name, item.quantity),
        ).fetchone()
    return row


@app.get("/items/{sku}")
def get_item(sku: str):
    with connect() as conn:
        row = conn.execute(
            "SELECT sku, name, quantity FROM inventory_items WHERE sku = %s",
            (sku,),
        ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="unknown sku")
    return row


@app.post("/reserve")
def reserve(change: QuantityChange):
    # Atomic conditional decrement: succeeds only if enough stock exists.
    with connect() as conn:
        row = conn.execute(
            """
            UPDATE inventory_items
               SET quantity = quantity - %s
             WHERE sku = %s
               AND quantity >= %s
            RETURNING sku, quantity
            """,
            (change.quantity, change.sku, change.quantity),
        ).fetchone()
    if row is None:
        raise HTTPException(status_code=409, detail="insufficient stock or unknown sku")
    return row


@app.post("/release")
def release(change: QuantityChange):
    with connect() as conn:
        row = conn.execute(
            """
            UPDATE inventory_items
               SET quantity = quantity + %s
             WHERE sku = %s
            RETURNING sku, quantity
            """,
            (change.quantity, change.sku),
        ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="unknown sku")
    return row
