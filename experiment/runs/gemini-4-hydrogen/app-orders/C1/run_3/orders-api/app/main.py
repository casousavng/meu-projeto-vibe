from contextlib import asynccontextmanager

import httpx
from fastapi import Depends, FastAPI, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import Base, engine, get_db, settings
from app.models import Order
from app.schemas import OrderCreate, OrderResponse


@asynccontextmanager
async def lifespan(app: FastAPI):
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    app.state.http_client = httpx.AsyncClient(
        base_url=settings.inventory_api_url,
        timeout=settings.inventory_timeout_seconds,
    )
    yield
    await app.state.http_client.aclose()
    await engine.dispose()


app = FastAPI(title="Orders API", version="1.0.0", lifespan=lifespan)


def get_http_client(request: Request) -> httpx.AsyncClient:
    return request.app.state.http_client


@app.get("/health", tags=["health"])
async def health_check() -> dict[str, str]:
    return {"status": "ok", "service": "orders-api"}


@app.post("/orders", response_model=OrderResponse, status_code=status.HTTP_201_CREATED)
async def create_order(
    payload: OrderCreate,
    db: AsyncSession = Depends(get_db),
    client: httpx.AsyncClient = Depends(get_http_client),
) -> Order:
    try:
        resp = await client.post(
            f"/items/{payload.sku}/reserve",
            json={"quantity": payload.quantity},
        )
    except httpx.RequestError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"Inventory service unreachable: {exc}",
        )

    if resp.status_code == status.HTTP_404_NOT_FOUND:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"SKU '{payload.sku}' not found in inventory",
        )
    if resp.status_code == status.HTTP_409_CONFLICT:
        detail = resp.json().get("detail", "Insufficient inventory")
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=detail)
    if resp.status_code >= 400:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Inventory service error ({resp.status_code})",
        )

    item_data = resp.json()
    unit_price_cents = int(item_data["unit_price_cents"])

    order = Order(
        sku=payload.sku,
        quantity=payload.quantity,
        unit_price_cents=unit_price_cents,
        total_price_cents=unit_price_cents * payload.quantity,
        status="CONFIRMED",
    )

    try:
        db.add(order)
        await db.commit()
        await db.refresh(order)
    except Exception as exc:
        await db.rollback()
        # Best-effort compensating release in inventory-api
        try:
            await client.post(
                f"/items/{payload.sku}/release",
                json={"quantity": payload.quantity},
            )
        except httpx.RequestError:
            pass
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to persist order: {exc}",
        )

    return order


@app.get("/orders", response_model=list[OrderResponse])
async def list_orders(db: AsyncSession = Depends(get_db)) -> list[Order]:
    result = await db.execute(select(Order).order_by(Order.id.desc()))
    return list(result.scalars().all())


@app.get("/orders/{order_id}", response_model=OrderResponse)
async def get_order(order_id: int, db: AsyncSession = Depends(get_db)) -> Order:
    result = await db.execute(select(Order).where(Order.id == order_id))
    order = result.scalar_one_or_none()
    if order is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Order not found")
    return order
