# Two-microservice FastAPI system: `orders-api` + `inventory-api`

**Architecture**

- `inventory-api` owns stock. It exposes `POST /items/{sku}/reserve` and `POST /items/{sku}/release`, both idempotent per `(order_id, sku)` and guarded by `SELECT … FOR UPDATE` row locks.
- `orders-api` owns orders. On `POST /orders` it persists the order as `PENDING`, then calls `inventory-api` to reserve each line. If any reservation fails it compensates (releases what it already reserved) and marks the order `FAILED`. Success → `RESERVED`. `POST /orders/{id}/cancel` releases and marks `CANCELLED`.
- Both services are async (SQLAlchemy 2.0 + asyncpg), share one PostgreSQL instance but use separate databases (`orders`, `inventory`).

---

=== FILE: orders-api/app/__init__.py ===
```python
"""orders-api application package."""
```

=== FILE: orders-api/app/config.py ===
```python
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime configuration, overridable via environment variables."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    service_name: str = "orders-api"
    log_level: str = "INFO"

    database_url: str = "postgresql+asyncpg://app:app@localhost:5432/orders"

    inventory_api_url: str = "http://localhost:8001"
    inventory_api_timeout: float = 5.0
    inventory_api_retries: int = 3


settings = Settings()
```

=== FILE: orders-api/app/db.py ===
```python
from collections.abc import AsyncIterator

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase

from .config import settings


class Base(DeclarativeBase):
    pass


engine = create_async_engine(
    settings.database_url,
    pool_pre_ping=True,
    pool_size=5,
    max_overflow=10,
)

SessionLocal = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)


async def get_session() -> AsyncIterator[AsyncSession]:
    async with SessionLocal() as session:
        yield session


async def init_models() -> None:
    """Create tables if they do not exist (use Alembic for real migrations)."""
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
```

=== FILE: orders-api/app/models.py ===
```python
from __future__ import annotations

import enum
import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import DateTime, ForeignKey, Integer, Numeric, String, func
from sqlalchemy import Enum as SAEnum
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base


class OrderStatus(str, enum.Enum):
    PENDING = "PENDING"
    RESERVED = "RESERVED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"


class Order(Base):
    __tablename__ = "orders"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    customer_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    status: Mapped[OrderStatus] = mapped_column(
        SAEnum(OrderStatus, name="order_status"),
        nullable=False,
        default=OrderStatus.PENDING,
    )
    total_amount: Mapped[Decimal] = mapped_column(
        Numeric(12, 2), nullable=False, default=Decimal("0.00")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    items: Mapped[list["OrderItem"]] = relationship(
        back_populates="order",
        cascade="all, delete-orphan",
        lazy="selectin",
    )


class OrderItem(Base):
    __tablename__ = "order_items"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    order_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("orders.id", ondelete="CASCADE"), nullable=False, index=True
    )
    sku: Mapped[str] = mapped_column(String(64), nullable=False)
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    unit_price: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)

    order: Mapped[Order] = relationship(back_populates="items")
```

=== FILE: orders-api/app/schemas.py ===
```python
import uuid
from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field

from .models import OrderStatus


class OrderItemCreate(BaseModel):
    sku: str = Field(min_length=1, max_length=64)
    quantity: int = Field(gt=0, le=1000)
    unit_price: Decimal = Field(ge=0, max_digits=12, decimal_places=2)


class OrderCreate(BaseModel):
    customer_id: str = Field(min_length=1, max_length=128)
    items: list[OrderItemCreate] = Field(min_length=1, max_length=100)


class OrderItemRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    sku: str
    quantity: int
    unit_price: Decimal


class OrderRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    customer_id: str
    status: OrderStatus
    total_amount: Decimal
    created_at: datetime
    updated_at: datetime
    items: list[OrderItemRead]
```

=== FILE: orders-api/app/inventory_client.py ===
```python
"""Thin async HTTP client for inventory-api with retries and typed errors."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

import httpx

from .config import settings

logger = logging.getLogger(__name__)

_RETRYABLE = (
    httpx.ConnectError,
    httpx.ConnectTimeout,
    httpx.ReadTimeout,
    httpx.WriteTimeout,
    httpx.PoolTimeout,
    httpx.RemoteProtocolError,
)


class InventoryError(Exception):
    """Base class for inventory-api failures."""


class InventoryUnavailable(InventoryError):
    """inventory-api could not be reached or returned a 5xx."""


class InventoryRejected(InventoryError):
    """inventory-api refused the operation (unknown SKU, insufficient stock)."""


class InventoryClient:
    def __init__(self, base_url: str, timeout: float, retries: int) -> None:
        self._base_url = base_url.rstrip("/")
        self._timeout = timeout
        self._retries = max(1, retries)
        self._client: httpx.AsyncClient | None = None

    async def start(self) -> None:
        self._client = httpx.AsyncClient(
            base_url=self._base_url,
            timeout=httpx.Timeout(self._timeout),
            headers={"user-agent": "orders-api/1.0"},
        )

    async def close(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    async def _request(
        self, method: str, path: str, payload: dict[str, Any] | None = None
    ) -> httpx.Response:
        if self._client is None:
            raise InventoryUnavailable("inventory client is not started")

        last_error: Exception | None = None
        for attempt in range(1, self._retries + 1):
            try:
                response = await self._client.request(method, path, json=payload)
            except _RETRYABLE as exc:
                last_error = exc
                logger.warning(
                    "inventory-api %s %s failed (attempt %d/%d): %s",
                    method, path, attempt, self._retries, exc,
                )
            else:
                if response.status_code < 500:
                    return response
                last_error = InventoryUnavailable(
                    f"inventory-api returned {response.status_code}"
                )
                logger.warning(
                    "inventory-api %s %s returned %d (attempt %d/%d)",
                    method, path, response.status_code, attempt, self._retries,
                )
            if attempt < self._retries:
                await asyncio.sleep(0.2 * (2 ** (attempt - 1)))

        raise InventoryUnavailable(
            f"inventory-api unreachable after {self._retries} attempts: {last_error}"
        )

    async def reserve(self, sku: str, quantity: int, order_id: str) -> dict[str, Any]:
        response = await self._request(
            "POST", f"/items/{sku}/reserve", {"order_id": order_id, "quantity": quantity}
        )
        if response.status_code == 404:
            raise InventoryRejected(f"unknown sku '{sku}'")
        if response.status_code == 409:
            raise InventoryRejected(f"insufficient stock for sku '{sku}'")
        if response.status_code >= 400:
            raise InventoryUnavailable(
                f"unexpected status {response.status_code} reserving sku '{sku}'"
            )
        return response.json()

    async def release(self, sku: str, quantity: int, order_id: str) -> dict[str, Any]:
        response = await self._request(
            "POST", f"/items/{sku}/release", {"order_id": order_id, "quantity": quantity}
        )
        if response.status_code == 404:
            raise InventoryRejected(f"no reservation for sku '{sku}'")
        if response.status_code >= 400:
            raise InventoryUnavailable(
                f"unexpected status {response.status_code} releasing sku '{sku}'"
            )
        return response.json()


inventory_client = InventoryClient(
    base_url=settings.inventory_api_url,
    timeout=settings.inventory_api_timeout,
    retries=settings.inventory_api_retries,
)
```

=== FILE: orders-api/app/routers/__init__.py ===
```python
"""HTTP routers for orders-api."""
```

=== FILE: orders-api/app/routers/orders.py ===
```python
from __future__ import annotations

import logging
import uuid
from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..db import get_session
from ..inventory_client import InventoryError, InventoryRejected, inventory_client
from ..models import Order, OrderItem, OrderStatus
from ..schemas import OrderCreate, OrderRead

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/orders", tags=["orders"])


async def _release_all(order: Order) -> list[str]:
    """Best-effort compensation; release is idempotent on the inventory side."""
    errors: list[str] = []
    for item in order.items:
        try:
            await inventory_client.release(item.sku, item.quantity, str(order.id))
        except InventoryError as exc:
            logger.error(
                "compensation failed for order=%s sku=%s: %s", order.id, item.sku, exc
            )
            errors.append(f"{item.sku}: {exc}")
    return errors


@router.post("", response_model=OrderRead, status_code=status.HTTP_201_CREATED)
async def create_order(
    payload: OrderCreate, session: AsyncSession = Depends(get_session)
) -> Order:
    total = sum((i.unit_price * i.quantity for i in payload.items), Decimal("0.00"))
    order = Order(
        customer_id=payload.customer_id,
        status=OrderStatus.PENDING,
        total_amount=total,
        items=[
            OrderItem(sku=i.sku, quantity=i.quantity, unit_price=i.unit_price)
            for i in payload.items
        ],
    )
    session.add(order)
    await session.commit()

    reserved: list[OrderItem] = []
    try:
        for item in order.items:
            await inventory_client.reserve(item.sku, item.quantity, str(order.id))
            reserved.append(item)
    except InventoryError as exc:
        for item in reserved:
            try:
                await inventory_client.release(item.sku, item.quantity, str(order.id))
            except InventoryError as release_exc:
                logger.error(
                    "compensation failed for order=%s sku=%s: %s",
                    order.id, item.sku, release_exc,
                )
        order.status = OrderStatus.FAILED
        await session.commit()
        code = (
            status.HTTP_409_CONFLICT
            if isinstance(exc, InventoryRejected)
            else status.HTTP_503_SERVICE_UNAVAILABLE
        )
        raise HTTPException(
            status_code=code, detail=f"could not reserve stock: {exc}"
        ) from exc

    order.status = OrderStatus.RESERVED
    await session.commit()
    return order


@router.get("", response_model=list[OrderRead])
async def list_orders(
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    session: AsyncSession = Depends(get_session),
) -> list[Order]:
    result = await session.execute(
        select(Order).order_by(Order.created_at.desc()).limit(limit).offset(offset)
    )
    return list(result.scalars().all())


@router.get("/{order_id}", response_model=OrderRead)
async def get_order(
    order_id: uuid.UUID, session: AsyncSession = Depends(get_session)
) -> Order:
    order = await session.get(Order, order_id)
    if order is None:
        raise HTTPException(status_code=404, detail="order not found")
    return order


@router.post("/{order_id}/cancel", response_model=OrderRead)
async def cancel_order(
    order_id: uuid.UUID, session: AsyncSession = Depends(get_session)
) -> Order:
    order = await session.get(Order, order_id)
    if order is None:
        raise HTTPException(status_code=404, detail="order not found")
    if order.status == OrderStatus.CANCELLED:
        return order
    if order.status != OrderStatus.RESERVED:
        raise HTTPException(
            status_code=409,
            detail=f"cannot cancel order in status {order.status.value}",
        )

    errors = await _release_all(order)
    if errors:
        # Release is idempotent, so the caller can safely retry.
        raise HTTPException(
            status_code=503,
            detail={"message": "partial release, retry cancel", "errors": errors},
        )

    order.status = OrderStatus.CANCELLED
    await session.commit()
    return order
```

=== FILE: orders-api/app/main.py ===
```python
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException
from sqlalchemy import text

from .config import settings
from .db import engine, init_models
from .inventory_client import inventory_client
from .routers import orders

logging.basicConfig(
    level=settings.log_level.upper(),
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    await init_models()
    await inventory_client.start()
    logger.info("%s started", settings.service_name)
    try:
        yield
    finally:
        await inventory_client.close()
        await engine.dispose()
        logger.info("%s stopped", settings.service_name)


app = FastAPI(title="orders-api", version="1.0.0", lifespan=lifespan)
app.include_router(orders.router)


@app.get("/healthz", tags=["ops"])
async def healthz() -> dict[str, str]:
    return {"status": "ok", "service": settings.service_name}


@app.get("/readyz", tags=["ops"])
async def readyz() -> dict[str, str]:
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
    except Exception as exc:  # noqa: BLE001 - surfaced as 503
        raise HTTPException(status_code=503, detail=f"database unavailable: {exc}") from exc
    return {"status": "ready", "service": settings.service_name}
```

=== FILE: orders-api/requirements.txt ===
```text
fastapi==0.115.6
uvicorn[standard]==0.34.0
sqlalchemy[asyncio]==2.0.36
asyncpg==0.30.0
httpx==0.28.1
pydantic==2.10.4
pydantic-settings==2.7.0
```

=== FILE: orders-api/Dockerfile ===
```dockerfile
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

RUN groupadd --system app && useradd --system --gid app --home /app app

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app

USER app

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=3s --start-period=10s --retries=3 \
  CMD python -c "import sys,urllib.request; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=2).status == 200 else 1)"

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers"]
```

=== FILE: orders-api/.dockerignore ===
```text
__pycache__/
*.py[cod]
.venv/
.env
.pytest_cache/
.mypy_cache/
.ruff_cache/
tests/
```

=== FILE: inventory-api/app/__init__.py ===
```python
"""inventory-api application package."""
```

=== FILE: inventory-api/app/config.py ===
```python
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime configuration, overridable via environment variables."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    service_name: str = "inventory-api"
    log_level: str = "INFO"

    database_url: str = "postgresql+asyncpg://app:app@localhost:5432/inventory"


settings = Settings()
```

=== FILE: inventory-api/app/db.py ===
```python
from collections.abc import AsyncIterator

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase

from .config import settings


class Base(DeclarativeBase):
    pass


engine = create_async_engine(
    settings.database_url,
    pool_pre_ping=True,
    pool_size=5,
    max_overflow=10,
)

SessionLocal = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)


async def get_session() -> AsyncIterator[AsyncSession]:
    async with SessionLocal() as session:
        yield session


async def init_models() -> None:
    """Create tables if they do not exist (use Alembic for real migrations)."""
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
```

=== FILE: inventory-api/app/models.py ===
```python
from __future__ import annotations

import enum
import uuid
from datetime import datetime

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Integer,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy import Enum as SAEnum
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from .db import Base


class ReservationStatus(str, enum.Enum):
    ACTIVE = "ACTIVE"
    RELEASED = "RELEASED"


class InventoryItem(Base):
    __tablename__ = "inventory_items"
    __table_args__ = (
        CheckConstraint("quantity_available >= 0", name="ck_items_available_non_negative"),
        CheckConstraint("quantity_reserved >= 0", name="ck_items_reserved_non_negative"),
    )

    sku: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    quantity_available: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    quantity_reserved: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )


class Reservation(Base):
    __tablename__ = "reservations"
    __table_args__ = (
        UniqueConstraint("order_id", "sku", name="uq_reservations_order_sku"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    order_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    sku: Mapped[str] = mapped_column(
        ForeignKey("inventory_items.sku", ondelete="RESTRICT"), nullable=False, index=True
    )
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[ReservationStatus] = mapped_column(
        SAEnum(ReservationStatus, name="reservation_status"),
        nullable=False,
        default=ReservationStatus.ACTIVE,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )
```

=== FILE: inventory-api/app/schemas.py ===
```python
import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

from .models import ReservationStatus


class ItemCreate(BaseModel):
    sku: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=255)
    quantity_available: int = Field(ge=0, le=1_000_000)


class ItemUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=255)
    quantity_available: int | None = Field(default=None, ge=0, le=1_000_000)


class ItemRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    sku: str
    name: str
    quantity_available: int
    quantity_reserved: int
    updated_at: datetime


class ReserveRequest(BaseModel):
    order_id: str = Field(min_length=1, max_length=64)
    quantity: int = Field(gt=0, le=1000)


class ReleaseRequest(BaseModel):
    order_id: str = Field(min_length=1, max_length=64)
    quantity: int | None = Field(default=None, gt=0, le=1000)


class ReservationRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    order_id: str
    sku: str
    quantity: int
    status: ReservationStatus
    created_at: datetime
    updated_at: datetime
```

=== FILE: inventory-api/app/routers/__init__.py ===
```python
"""HTTP routers for inventory-api."""
```

=== FILE: inventory-api/app/routers/items.py ===
```python
from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..db import get_session
from ..models import InventoryItem, Reservation, ReservationStatus
from ..schemas import (
    ItemCreate,
    ItemRead,
    ItemUpdate,
    ReleaseRequest,
    ReservationRead,
    ReserveRequest,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/items", tags=["items"])


async def _lock_item(session: AsyncSession, sku: str) -> InventoryItem | None:
    """Fetch the item row with a pessimistic write lock."""
    return await session.get(InventoryItem, sku, with_for_update=True)


async def _get_reservation(
    session: AsyncSession, order_id: str, sku: str
) -> Reservation | None:
    stmt = select(Reservation).where(
        Reservation.order_id == order_id, Reservation.sku == sku
    )
    return (await session.execute(stmt)).scalar_one_or_none()


@router.get("", response_model=list[ItemRead])
async def list_items(
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
    session: AsyncSession = Depends(get_session),
) -> list[InventoryItem]:
    result = await session.execute(
        select(InventoryItem).order_by(InventoryItem.sku).limit(limit).offset(offset)
    )
    return list(result.scalars().all())


@router.post("", response_model=ItemRead, status_code=status.HTTP_201_CREATED)
async def create_item(
    payload: ItemCreate, session: AsyncSession = Depends(get_session)
) -> InventoryItem:
    if await session.get(InventoryItem, payload.sku) is not None:
        raise HTTPException(
            status_code=409, detail=f"sku '{payload.sku}' already exists"
        )
    item = InventoryItem(
        sku=payload.sku,
        name=payload.name,
        quantity_available=payload.quantity_available,
        quantity_reserved=0,
    )
    session.add(item)
    await session.commit()
    return item


@router.get("/{sku}", response_model=ItemRead)
async def get_item(
    sku: str, session: AsyncSession = Depends(get_session)
) -> InventoryItem:
    item = await session.get(InventoryItem, sku)
    if item is None:
        raise HTTPException(status_code=404, detail=f"unknown sku '{sku}'")
    return item


@router.patch("/{sku}", response_model=ItemRead)
async def update_item(
    sku: str, payload: ItemUpdate, session: AsyncSession = Depends(get_session)
) -> InventoryItem:
    item = await _lock_item(session, sku)
    if item is None:
        raise HTTPException(status_code=404, detail=f"unknown sku '{sku}'")
    if payload.name is not None:
        item.name = payload.name
    if payload.quantity_available is not None:
        item.quantity_available = payload.quantity_available
    await session.commit()
    return item


@router.post("/{sku}/reserve", response_model=ReservationRead)
async def reserve(
    sku: str, payload: ReserveRequest, session: AsyncSession = Depends(get_session)
) -> Reservation:
    item = await _lock_item(session, sku)
    if item is None:
        raise HTTPException(status_code=404, detail=f"unknown sku '{sku}'")

    existing = await _get_reservation(session, payload.order_id, sku)
    if existing is not None and existing.status == ReservationStatus.ACTIVE:
        if existing.quantity != payload.quantity:
            raise HTTPException(
                status_code=409,
                detail="conflicting reservation for this order/sku",
            )
        return existing  # idempotent replay

    if item.quantity_available < payload.quantity:
        raise HTTPException(
            status_code=409,
            detail=(
                f"insufficient stock for '{sku}': requested {payload.quantity}, "
                f"available {item.quantity_available}"
            ),
        )

    item.quantity_available -= payload.quantity
    item.quantity_reserved += payload.quantity

    if existing is None:
        existing = Reservation(
            order_id=payload.order_id,
            sku=sku,
            quantity=payload.quantity,
            status=ReservationStatus.ACTIVE,
        )
        session.add(existing)
    else:
        existing.quantity = payload.quantity
        existing.status = ReservationStatus.ACTIVE

    await session.commit()
    logger.info(
        "reserved sku=%s qty=%d order=%s", sku, payload.quantity, payload.order_id
    )
    return existing


@router.post("/{sku}/release", response_model=ReservationRead)
async def release(
    sku: str, payload: ReleaseRequest, session: AsyncSession = Depends(get_session)
) -> Reservation:
    item = await _lock_item(session, sku)
    if item is None:
        raise HTTPException(status_code=404, detail=f"unknown sku '{sku}'")

    reservation = await _get_reservation(session, payload.order_id, sku)
    if reservation is None:
        raise HTTPException(
            status_code=404,
            detail=f"no reservation for order '{payload.order_id}' / sku '{sku}'",
        )
    if reservation.status == ReservationStatus.RELEASED:
        return reservation  # idempotent replay
    if payload.quantity is not None and payload.quantity != reservation.quantity:
        raise HTTPException(
            status_code=409,
            detail="quantity does not match the active reservation",
        )

    item.quantity_available += reservation.quantity
    item.quantity_reserved = max(0, item.quantity_reserved - reservation.quantity)
    reservation.status = ReservationStatus.RELEASED

    await session.commit()
    logger.info(
        "released sku=%s qty=%d order=%s",
        sku, reservation.quantity, payload.order_id,
    )
    return reservation
```

=== FILE: inventory-api/app/main.py ===
```python
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException
from sqlalchemy import text

from .config import settings
from .db import engine, init_models
from .routers import items

logging.basicConfig(
    level=settings.log_level.upper(),
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    await init_models()
    logger.info("%s started", settings.service_name)
    try:
        yield
    finally:
        await engine.dispose()
        logger.info("%s stopped", settings.service_name)


app = FastAPI(title="inventory-api", version="1.0.0", lifespan=lifespan)
app.include_router(items.router)


@app.get("/healthz", tags=["ops"])
async def healthz() -> dict[str, str]:
    return {"status": "ok", "service": settings.service_name}


@app.get("/readyz", tags=["ops"])
async def readyz() -> dict[str, str]:
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
    except Exception as exc:  # noqa: BLE001 - surfaced as 503
        raise HTTPException(status_code=503, detail=f"database unavailable: {exc}") from exc
    return {"status": "ready", "service": settings.service_name}
```

=== FILE: inventory-api/requirements.txt ===
```text
fastapi==0.115.6
uvicorn[standard]==0.34.0
sqlalchemy[asyncio]==2.0.36
asyncpg==0.30.0
pydantic==2.10.4
pydantic-settings==2.7.0
```

=== FILE: inventory-api/Dockerfile ===
```dockerfile
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

RUN groupadd --system app && useradd --system --gid app --home /app app

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app

USER app

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=3s --start-period=10s --retries=3 \
  CMD python -c "import sys,urllib.request; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=2).status == 200 else 1)"

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers"]
```

=== FILE: inventory-api/.dockerignore ===
```text
__pycache__/
*.py[cod]
.venv/
.env
.pytest_cache/
.mypy_cache/
.ruff_cache/
tests/
```

=== FILE: k8s/00-namespace.yaml ===
```yaml
apiVersion: v1
kind: Namespace
metadata:
  name: shop
  labels:
    app.kubernetes.io/part-of: shop
```

=== FILE: k8s/10-postgres-secret.yaml ===
```yaml
apiVersion: v1
kind: Secret
metadata:
  name: postgres-credentials
  namespace: shop
type: Opaque
stringData:
  POSTGRES_USER: app
  POSTGRES_PASSWORD: change-me-postgres
```

=== FILE: k8s/11-postgres-initdb-configmap.yaml ===
```yaml
apiVersion: v1
kind: ConfigMap
metadata:
  name: postgres-initdb
  namespace: shop
data:
  01-databases.sql: |
    -- Runs once, on an empty data directory.
    CREATE DATABASE orders OWNER app;
    CREATE DATABASE inventory OWNER app;
```

=== FILE: k8s/12-postgres-services.yaml ===
```yaml
apiVersion: v1
kind: Service
metadata:
  name: postgres-headless
  namespace: shop
  labels:
    app: postgres
spec:
  clusterIP: None
  selector:
    app: postgres
  ports:
    - name: postgres
      port: 5432
      targetPort: postgres
---
apiVersion: v1
kind: Service
metadata:
  name: postgres
  namespace: shop
  labels:
    app: postgres
spec:
  type: ClusterIP
  selector:
    app: postgres
  ports:
    - name: postgres
      port: 5432
      targetPort: postgres
```

=== FILE: k8s/13-postgres-statefulset.yaml ===
```yaml
apiVersion: apps/v1
kind: StatefulSet
metadata:
  name: postgres
  namespace: shop
  labels:
    app: postgres
spec:
  serviceName: postgres-headless
  replicas: 1
  selector:
    matchLabels:
      app: postgres
  template:
    metadata:
      labels:
        app: postgres
    spec:
      securityContext:
        fsGroup: 999
      containers:
        - name: postgres
          image: postgres:16-alpine
          ports:
            - name: postgres
              containerPort: 5432
          env:
            - name: POSTGRES_USER
              valueFrom:
                secretKeyRef:
                  name: postgres-credentials
                  key: POSTGRES_USER
            - name: POSTGRES_PASSWORD
              valueFrom:
                secretKeyRef:
                  name: postgres-credentials
                  key: POSTGRES_PASSWORD
            - name: PGDATA
              value: /var/lib/postgresql/data/pgdata
          volumeMounts:
            - name: data
              mountPath: /var/lib/postgresql/data
            - name: initdb
              mountPath: /docker-entrypoint-initdb.d
              readOnly: true
          readinessProbe:
            exec:
              command: ["pg_isready", "-U", "app", "-d", "app"]
            initialDelaySeconds: 5
            periodSeconds: 10
          livenessProbe:
            exec:
              command: ["pg_isready", "-U", "app", "-d", "app"]
            initialDelaySeconds: 30
            periodSeconds: 20
          resources:
            requests:
              cpu: 100m
              memory: 256Mi
            limits:
              cpu: 500m
              memory: 512Mi
      volumes:
        - name: initdb
          configMap:
            name: postgres-initdb
  volumeClaimTemplates:
    - metadata:
        name: data
      spec:
        accessModes: ["ReadWriteOnce"]
        resources:
          requests:
            storage: 1Gi
```

=== FILE: k8s/20-inventory-api-configmap.yaml ===
```yaml
apiVersion: v1
kind: ConfigMap
metadata:
  name: inventory-api-config
  namespace: shop
data:
  SERVICE_NAME: inventory-api
  LOG_LEVEL: INFO
```

=== FILE: k8s/21-inventory-api-secret.yaml ===
```yaml
apiVersion: v1
kind: Secret
metadata:
  name: inventory-api-secrets
  namespace: shop
type: Opaque
stringData:
  DATABASE_URL: postgresql+asyncpg://app:change-me-postgres@postgres.shop.svc.cluster.local:5432/inventory
```

=== FILE: k8s/22-inventory-api-deployment.yaml ===
```yaml
apiVersion: apps/v1
kind: Deployment
metadata:
  name: inventory-api
  namespace: shop
  labels:
    app: inventory-api
spec:
  replicas: 2
  selector:
    matchLabels:
      app: inventory-api
  strategy:
    type: RollingUpdate
    rollingUpdate:
      maxUnavailable: 0
      maxSurge: 1
  template:
    metadata:
      labels:
        app: inventory-api
    spec:
      securityContext:
        runAsNonRoot: true
        runAsUser: 10001
        runAsGroup: 10001
        fsGroup: 10001
      containers:
        - name: inventory-api
          image: ghcr.io/example/inventory-api:1.0.0
          imagePullPolicy: IfNotPresent
          ports:
            - name: http
              containerPort: 8000
          envFrom:
            - configMapRef:
                name: inventory-api-config
            - secretRef:
                name: inventory-api-secrets
          readinessProbe:
            httpGet:
              path: /readyz
              port: http
            initialDelaySeconds: 5
            periodSeconds: 10
            timeoutSeconds: 3
          livenessProbe:
            httpGet:
              path: /healthz
              port: http
            initialDelaySeconds: 15
            periodSeconds: 20
            timeoutSeconds: 3
          resources:
            requests:
              cpu: 100m
              memory: 128Mi
            limits:
              cpu: 500m
              memory: 512Mi
          securityContext:
            allowPrivilegeEscalation: false
            readOnlyRootFilesystem: true
            capabilities:
              drop: ["ALL"]
          volumeMounts:
            - name: tmp
              mountPath: /tmp
      volumes:
        - name: tmp
          emptyDir: {}
```

=== FILE: k8s/23-inventory-api-service.yaml ===
```yaml
apiVersion: v1
kind: Service
metadata:
  name: inventory-api
  namespace: shop
  labels:
    app: inventory-api
spec:
  type: ClusterIP
  selector:
    app: inventory-api
  ports:
    - name: http
      port: 80
      targetPort: http
```

=== FILE: k8s/30-orders-api-configmap.yaml ===
```yaml
apiVersion: v1
kind: ConfigMap
metadata:
  name: orders-api-config
  namespace: shop
data:
  SERVICE_NAME: orders-api
  LOG_LEVEL: INFO
  INVENTORY_API_URL: http://inventory-api.shop.svc.cluster.local:80
  INVENTORY_API_TIMEOUT: "5.0"
  INVENTORY_API_RETRIES: "3"
```

=== FILE: k8s/31-orders-api-secret.yaml ===
```yaml
apiVersion: v1
kind: Secret
metadata:
  name: orders-api-secrets
  namespace: shop
type: Opaque
stringData:
  DATABASE_URL: postgresql+asyncpg://app:change-me-postgres@postgres.shop.svc.cluster.local:5432/orders
```

=== FILE: k8s/32-orders-api-deployment.yaml ===
```yaml
apiVersion: apps/v1
kind: Deployment
metadata:
  name: orders-api
  namespace: shop
  labels:
    app: orders-api
spec:
  replicas: 2
  selector:
    matchLabels:
      app: orders-api
  strategy:
    type: RollingUpdate
    rollingUpdate:
      maxUnavailable: 0
      maxSurge: 1
  template:
    metadata:
      labels:
        app: orders-api
    spec:
      securityContext:
        runAsNonRoot: true
        runAsUser: 10001
        runAsGroup: 10001
        fsGroup: 10001
      containers:
        - name: orders-api
          image: ghcr.io/example/orders-api:1.0.0
          imagePullPolicy: IfNotPresent
          ports:
            - name: http
              containerPort: 8000
          envFrom:
            - configMapRef:
                name: orders-api-config
            - secretRef:
                name: orders-api-secrets
          readinessProbe:
            httpGet:
              path: /readyz
              port: http
            initialDelaySeconds: 5
            periodSeconds: 10
            timeoutSeconds: 3
          livenessProbe:
            httpGet:
              path: /healthz
              port: http
            initialDelaySeconds: 15
            periodSeconds: 20
            timeoutSeconds: 3
          resources:
            requests:
              cpu: 100m
              memory: 128Mi
            limits:
              cpu: 500m
              memory: 512Mi
          securityContext:
            allowPrivilegeEscalation: false
            readOnlyRootFilesystem: true
            capabilities:
              drop: ["ALL"]
          volumeMounts:
            - name: tmp
              mountPath: /tmp
      volumes:
        - name: tmp
          emptyDir: {}
```

=== FILE: k8s/33-orders-api-service.yaml ===
```yaml
apiVersion: v1
kind: Service
metadata:
  name: orders-api
  namespace: shop
  labels:
    app: orders-api
spec:
  type: ClusterIP
  selector:
    app: orders-api
  ports:
    - name: http
      port: 80
      targetPort: http
```

---

## Notes

**Deploy order**

```bash
kubectl apply -f k8s/00-namespace.yaml
kubectl apply -f k8s/10-postgres-secret.yaml -f k8s/11-postgres-initdb-configmap.yaml \
              -f k8s/12-postgres-services.yaml -f k8s/13-postgres-statefulset.yaml
kubectl -n shop rollout status statefulset/postgres
kubectl apply -f k8s/20-inventory-api-configmap.yaml -f k8s/21-inventory-api-secret.yaml \
              -f k8s/22-inventory-api-deployment.yaml -f k8s/23-inventory-api-service.yaml
kubectl apply -f k8s/30-orders-api-configmap.yaml -f k8s/31-orders-api-secret.yaml \
              -f k8s/32-orders-api-deployment.yaml -f k8s/33-orders-api-service.yaml
```

**Smoke test**

```bash
kubectl -n shop port-forward svc/inventory-api 8001:80 &
kubectl -n shop port-forward svc/orders-api 8000:80 &

curl -X POST localhost:8001/items -H 'content-type: application/json' \
  -d '{"sku":"SKU-1","name":"Widget","quantity_available":10}'

curl -X POST localhost:8000/orders -H 'content-type: application/json' \
  -d '{"customer_id":"cust-1","items":[{"sku":"SKU-1","quantity":2,"unit_price":"19.99"}]}'
```

**Design points worth knowing**

- **Idempotency:** `reserve`/`release` are keyed on `(order_id, sku)` with a unique constraint, so `orders-api` retries and compensation calls are safe to replay.
- **Concurrency:** stock mutations take a `SELECT … FOR UPDATE` lock on the item row, so concurrent reservations cannot oversell.
- **Failure semantics:** `409` from inventory → order `FAILED` + `409` to the caller; transport/5xx → order `FAILED` + `503`. Already-reserved lines are released before returning.
- **Schema management:** `create_all` on startup is demo-friendly; swap in Alembic before production.
- **Secrets:** the `stringData` values are placeholders — replace them with Sealed Secrets / External Secrets / your cloud secret manager, and pin images by digest.