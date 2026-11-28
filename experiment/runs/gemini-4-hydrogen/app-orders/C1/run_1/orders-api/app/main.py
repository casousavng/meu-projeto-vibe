from contextlib import asynccontextmanager
from decimal import Decimal

import httpx
from fastapi import Depends, FastAPI, HTTPException, Request, status
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.database import Base, engine, get_db
from app.models import Order
from app.schemas import OrderCreate, OrderResponse


@asynccontextmanager
async def lifespan(app_instance: FastAPI):
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    app_instance.state.http_client = httpx.AsyncClient(
        base_url=settings.inventory_api_url,
        timeout=settings.request_timeout_seconds,
    )
    yield
    await app_instance.state.http_client.aclose()
    await engine.dispose()


app = FastAPI(title=settings.service_name, lifespan=lifespan)


def get_http_client(request: Request) -> httpx.AsyncClient:
    return request.app.state.http_client


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok", "service": settings.service_name}


@app.get("/ready")
async def ready(db: AsyncSession = Depends(get_db)) -> dict[str, str]:
    await db.execute(text("SELECT 1"))
    return {"status": "ready"}


@app.post("/orders", response_model=OrderResponse, status_code=status.HTTP_201_CREATED)
async def create_order(
    payload: OrderCreate,
    db: AsyncSession = Depends(get_db),
    client: httpx.AsyncClient = Depends(get_http_client),
) -> Order:
    try:
        response = await client.post(
            f"/items/{payload.sku}/reserve",
            json={"quantity": payload.quantity},
        )
    except httpx.RequestError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"Inventory service unreachable: {exc}",
        ) from exc

    if response.status_code == status.HTTP_404_NOT_FOUND:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="SKU not found")
    if response.status_code == status.HTTP_409_CONFLICT:
        detail = response.json().get("detail", "Insufficient inventory")
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=detail)
    if response.is_error:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Failed to reserve inventory",
        )

    reservation = response.json()
    unit_price = Decimal(str(reservation["unit_price"]))
    total_price = (unit_price * payload.quantity).quantize(Decimal("0.01"))

    order = Order(
        sku=payload.sku,
        quantity=payload.quantity,
        unit_price=unit_price,
        total_price=total_price,
        status="CONFIRMED",
    )
    db.add(order)

    try:
        await db.commit()
        await db.refresh(order)
    except Exception as exc:
        await db.rollback()
        # Best-effort compensation if persisting the order fails
        try:
            await client.post(
                f"/items/{payload.sku}/release",
                json={"quantity": payload.quantity},
            )
        except httpx.RequestError:
            pass
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to persist order",
        ) from exc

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
