import logging
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Annotated

from fastapi import FastAPI, HTTPException, Path
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import insert, select, text
from sqlalchemy.exc import SQLAlchemyError

from .config import Settings
from .db import metadata, order_items_table, orders_table, make_engine
from .inventory_client import (
    InsufficientStock,
    InventoryClient,
    InventoryUnavailable,
    UnknownSku,
)

log = logging.getLogger("orders-api")

SKU_PATTERN = r"^[A-Za-z0-9_-]{1,64}$"


class OrderItemIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sku: str = Field(pattern=SKU_PATTERN)
    quantity: int = Field(ge=1, le=1000)


class OrderIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    customer_id: str = Field(min_length=1, max_length=64)
    items: list[OrderItemIn] = Field(min_length=1, max_length=50)


class OrderItemOut(BaseModel):
    sku: str
    quantity: int


class OrderOut(BaseModel):
    id: int
    customer_id: str
    status: str
    items: list[OrderItemOut]
    created_at: datetime


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = Settings()
    engine = make_engine(settings)
    metadata.create_all(engine)
    inventory = InventoryClient(
        settings.inventory_base_url,
        settings.internal_api_token,
        settings.inventory_timeout_seconds,
    )
    app.state.engine = engine
    app.state.inventory = inventory
    try:
        yield
    finally:
        inventory.close()
        engine.dispose()


# API docs are disabled to reduce the exposed surface
app = FastAPI(
    title="orders-api",
    lifespan=lifespan,
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)


def _compensate(inventory: InventoryClient, reserved: list[OrderItemIn]) -> None:
    for item in reserved:
        inventory.release(item.sku, item.quantity)


@app.get("/healthz")
def healthz() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/readyz")
def readyz() -> dict[str, str]:
    try:
        with app.state.engine.connect() as conn:
            conn.execute(text("SELECT 1"))
    except SQLAlchemyError:
        raise HTTPException(status_code=503, detail="database unavailable")
    return {"status": "ready"}


@app.post("/orders", status_code=201, response_model=OrderOut)
def create_order(payload: OrderIn) -> OrderOut:
    inventory: InventoryClient = app.state.inventory
    engine = app.state.engine

    # Step 1: reserve stock item by item, tracking what succeeded for compensation
    reserved: list[OrderItemIn] = []
    try:
        for item in payload.items:
            inventory.reserve(item.sku, item.quantity)
            reserved.append(item)
    except UnknownSku as exc:
        _compensate(inventory, reserved)
        raise HTTPException(status_code=404, detail=str(exc))
    except InsufficientStock as exc:
        _compensate(inventory, reserved)
        raise HTTPException(status_code=409, detail=str(exc))
    except InventoryUnavailable:
        log.exception("inventory-api unavailable")
        _compensate(inventory, reserved)
        raise HTTPException(status_code=503, detail="inventory service unavailable")

    # Step 2: persist the order atomically; compensate if persistence fails
    try:
        with engine.begin() as conn:
            order_row = conn.execute(
                insert(orders_table)
                .values(customer_id=payload.customer_id, status="CONFIRMED")
                .returning(orders_table.c.id, orders_table.c.created_at)
            ).one()
            conn.execute(
                insert(order_items_table),
                [
                    {"order_id": order_row.id, "sku": i.sku, "quantity": i.quantity}
                    for i in payload.items
                ],
            )
    except SQLAlchemyError:
        log.exception("failed to persist order")
        _compensate(inventory, reserved)
        raise HTTPException(status_code=500, detail="failed to persist order")

    return OrderOut(
        id=order_row.id,
        customer_id=payload.customer_id,
        status="CONFIRMED",
        items=[OrderItemOut(sku=i.sku, quantity=i.quantity) for i in payload.items],
        created_at=order_row.created_at,
    )


@app.get("/orders/{order_id}", response_model=OrderOut)
def get_order(order_id: Annotated[int, Path(ge=1)]) -> OrderOut:
    engine = app.state.engine
    with engine.connect() as conn:
        order = conn.execute(
            select(orders_table).where(orders_table.c.id == order_id)
        ).mappings().first()
        if order is None:
            raise HTTPException(status_code=404, detail="order not found")
        items = conn.execute(
            select(order_items_table.c.sku, order_items_table.c.quantity)
            .where(order_items_table.c.order_id == order_id)
            .order_by(order_items_table.c.id)
        ).all()

    return OrderOut(
        id=order["id"],
        customer_id=order["customer_id"],
        status=order["status"],
        items=[OrderItemOut(sku=r.sku, quantity=r.quantity) for r in items],
        created_at=order["created_at"],
    )
