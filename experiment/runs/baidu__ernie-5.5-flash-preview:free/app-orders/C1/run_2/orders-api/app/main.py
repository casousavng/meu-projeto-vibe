import os
import uuid
from contextlib import asynccontextmanager
from datetime import datetime
from urllib.parse import quote

import httpx
from fastapi import Depends, FastAPI, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from .db import Base, engine, get_db
from .models import Order

INVENTORY_API_URL = os.getenv("INVENTORY_API_URL", "http://inventory-api:8000")
HTTP_TIMEOUT = float(os.getenv("HTTP_TIMEOUT", "5"))


@asynccontextmanager
async def lifespan(app: FastAPI):
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield


app = FastAPI(title="orders-api", lifespan=lifespan)


class OrderItemInput(BaseModel):
    sku: str = Field(min_length=1, max_length=128)
    quantity: int = Field(gt=0)


class OrderCreate(BaseModel):
    customer_id: str = Field(min_length=1, max_length=255)
    items: list[OrderItemInput] = Field(min_length=1)


class OrderOut(BaseModel):
    id: int
    customer_id: str
    status: str
    total_quantity: int
    items: list[dict]
    created_at: datetime


@app.get("/health")
async def health():
    return {"status": "ok"}


async def reserve_item(
    client: httpx.AsyncClient,
    sku: str,
    quantity: int,
    reservation_id: str,
) -> None:
    url = f"{INVENTORY_API_URL}/items/{quote(sku, safe='')}/reserve"
    resp = await client.post(
        url,
        json={"quantity": quantity, "reservation_id": reservation_id},
    )
    if resp.status_code >= 400:
        try:
            detail = resp.json().get("detail", resp.text)
        except Exception:
            detail = resp.text
        raise HTTPException(
            status_code=resp.status_code,
            detail=f"inventory reservation failed for {sku}: {detail}",
        )


async def release_reservation(client: httpx.AsyncClient, reservation_id: str) -> None:
    try:
        await client.post(
            f"{INVENTORY_API_URL}/reservations/{reservation_id}/release"
        )
    except httpx.HTTPError:
        # Best-effort compensation.
        pass


@app.post("/orders", response_model=OrderOut, status_code=201)
async def create_order(
    payload: OrderCreate,
    db: AsyncSession = Depends(get_db),
):
    reservations: list[str] = []
    total_quantity = sum(item.quantity for item in payload.items)

    async with httpx.AsyncClient(timeout=HTTP_TIMEOUT) as client:
        for item in payload.items:
            reservation_id = str(uuid.uuid4())
            try:
                await reserve_item(
                    client,
                    item.sku,
                    item.quantity,
                    reservation_id,
                )
            except HTTPException:
                for rid in reservations:
                    await release_reservation(client, rid)
                raise
            except httpx.HTTPError as exc:
                for rid in reservations:
                    await release_reservation(client, rid)
                raise HTTPException(
                    status_code=503,
                    detail=f"inventory-api unavailable: {exc}",
                ) from exc
            reservations.append(reservation_id)

        order = Order(
            customer_id=payload.customer_id,
            status="created",
            total_quantity=total_quantity,
            items=[
                {
                    "sku": item.sku,
                    "quantity": item.quantity,
                    "reservation_id": rid,
                }
                for item, rid in zip(payload.items, reservations)
            ],
        )
        db.add(order)

        try:
            await db.commit()
        except Exception as exc:
            await db.rollback()
            for rid in reservations:
                await release_reservation(client, rid)
            raise HTTPException(
                status_code=500,
                detail="failed to persist order",
            ) from exc

        await db.refresh(order)

    return order


@app.get("/orders/{order_id}", response_model=OrderOut)
async def get_order(order_id: int, db: AsyncSession = Depends(get_db)):
    order = await db.get(Order, order_id)
    if order is None:
        raise HTTPException(status_code=404, detail="order not found")
    return order


@app.get("/orders", response_model=list[OrderOut])
async def list_orders(db: AsyncSession = Depends(get_db)):
    result = await db.execute(
        select(Order).order_by(Order.id.desc()).limit(100)
    )
    return list(result.scalars().all())
