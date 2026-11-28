Here's a complete two-microservice FastAPI system with orders-api and inventory-api, backed by PostgreSQL, including Dockerfiles, Kubernetes manifests, and a docker-compose setup for local development.
```markdown
=== FILE: README.md ===
# Orders + Inventory microservices

Two FastAPI services backed by PostgreSQL:

- **inventory-api** — owns stock levels and reservations (`/inventory/...`).
- **orders-api** — owns orders, calls inventory-api over HTTP to reserve stock, then persists the order (`/orders/...`).

```
client ──► orders-api ──HTTP──► inventory-api
              │                     │
         orders-db             inventory-db
```

## Order flow

1. `POST /orders` generates an order UUID up front.
2. orders-api calls `POST /inventory/reservations` on inventory-api with that UUID as the
   idempotency key. inventory-api locks the SKU rows (`SELECT ... FOR UPDATE`), checks
   availability, and moves quantity from `available` to `reserved`.
3. If the reservation succeeds, orders-api persists the order with status `confirmed`.
4. If persistence fails, orders-api compensates by calling
   `DELETE /inventory/reservations/{order_id}` (best effort).
5. If inventory rejects (404 unknown SKU / 409 insufficient stock) orders-api returns 409;
   if inventory is unreachable it returns 503.

## Local run (docker compose)

```bash
docker compose up --build
```

Seed some stock:

```bash
curl -X PUT localhost:8001/inventory/SKU-1 \
  -H 'content-type: application/json' \
  -d '{"name":"Widget","quantity_available":100,"unit_price_cents":1999}'

curl -X PUT localhost:8001/inventory/SKU-2 \
  -H 'content-type: application/json' \
  -d '{"name":"Gadget","quantity_available":50,"unit_price_cents":4999}'
```

Place an order:

```bash
curl -X POST localhost:8000/orders \
  -H 'content-type: application/json' \
  -d '{"customer_id":"cust-1","items":[{"sku":"SKU-1","quantity":2,"unit_price_cents":1999}]}'
```

## Kubernetes

```bash
kubectl apply -f k8s/namespace.yaml
kubectl apply -f k8s/postgres-orders.yaml
kubectl apply -f k8s/postgres-inventory.yaml
kubectl apply -f k8s/inventory-api.yaml
kubectl apply -f k8s/orders-api.yaml
kubectl apply -f k8s/ingress.yaml
```

Replace the `image:` fields with your registry paths before applying.

## Notes / production hardening

- Schema is created with `Base.metadata.create_all` at startup for demo simplicity.
  In production use Alembic migrations run as a Kubernetes `Job` / init container.
- Secrets in the manifests are plaintext placeholders — use Sealed Secrets, External
  Secrets, or a cloud secret manager.
- The reservation call is idempotent on `order_id`, so retries are safe.

=== FILE: docker-compose.yml ===
services:
  orders-db:
    image: postgres:16-alpine
    environment:
      POSTGRES_USER: orders
      POSTGRES_PASSWORD: orders
      POSTGRES_DB: orders
    ports:
      - "5432:5432"
    volumes:
      - orders-db-data:/var/lib/postgresql/data
    healthcheck:
      test: ["CMD-SHELL", "pg_isready -U orders -d orders"]
      interval: 5s
      timeout: 3s
      retries: 10

  inventory-db:
    image: postgres:16-alpine
    environment:
      POSTGRES_USER: inventory
      POSTGRES_PASSWORD: inventory
      POSTGRES_DB: inventory
    ports:
      - "5433:5432"
    volumes:
      - inventory-db-data:/var/lib/postgresql/data
    healthcheck:
      test: ["CMD-SHELL", "pg_isready -U inventory -d inventory"]
      interval: 5s
      timeout: 3s
      retries: 10

  inventory-api:
    build: ./inventory-api
    environment:
      DATABASE_URL: postgresql+asyncpg://inventory:inventory@inventory-db:5432/inventory
    ports:
      - "8001:8000"
    depends_on:
      inventory-db:
        condition: service_healthy

  orders-api:
    build: ./orders-api
    environment:
      DATABASE_URL: postgresql+asyncpg://orders:orders@orders-db:5432/orders
      INVENTORY_API_URL: http://inventory-api:8000
    ports:
      - "8000:8000"
    depends_on:
      orders-db:
        condition: service_healthy
      inventory-api:
        condition: service_started

volumes:
  orders-db-data:
  inventory-db-data:

=== FILE: orders-api/requirements.txt ===
fastapi==0.115.0
uvicorn[standard]==0.30.6
sqlalchemy[asyncio]==2.0.35
asyncpg==0.29.0
pydantic==2.9.2
pydantic-settings==2.5.2
httpx==0.27.2

=== FILE: orders-api/Dockerfile ===
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

RUN apt-get update \
    && apt-get install -y --no-install-recommends curl \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app

RUN useradd --create-home --uid 10001 appuser \
    && chown -R appuser:appuser /app
USER appuser

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=3s --start-period=10s --retries=3 \
    CMD curl -fsS http://localhost:8000/healthz || exit 1

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]

=== FILE: orders-api/.dockerignore ===
__pycache__/
*.py[cod]
.venv/
.env
.pytest_cache/
.mypy_cache/
.git/
*.md

=== FILE: orders-api/app/__init__.py ===
"""orders-api application package."""

=== FILE: orders-api/app/config.py ===
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "postgresql+asyncpg://orders:orders@localhost:5432/orders"
    inventory_api_url: str = "http://localhost:8001"
    inventory_timeout_seconds: float = 5.0
    log_level: str = "INFO"


settings = Settings()

=== FILE: orders-api/app/db.py ===
from collections.abc import AsyncIterator

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase

from .config import settings

engine = create_async_engine(settings.database_url, pool_pre_ping=True, future=True)

SessionLocal = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)


class Base(DeclarativeBase):
    pass


async def get_session() -> AsyncIterator[AsyncSession]:
    async with SessionLocal() as session:
        yield session


async def init_db() -> None:
    # Demo convenience: create tables on startup. Use Alembic in production.
    from . import models  # noqa: F401  (register mappers)

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

=== FILE: orders-api/app/models.py ===
import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Integer, String, func
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base


class Order(Base):
    __tablename__ = "orders"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    customer_id: Mapped[str] = mapped_column(String(128), index=True, nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="pending")
    total_cents: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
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
        UUID(as_uuid=True),
        ForeignKey("orders.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    sku: Mapped[str] = mapped_column(String(64), nullable=False)
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    unit_price_cents: Mapped[int] = mapped_column(Integer, nullable=False)

    order: Mapped[Order] = relationship(back_populates="items")

=== FILE: orders-api/app/schemas.py ===
from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class OrderItemIn(BaseModel):
    sku: str = Field(min_length=1, max_length=64)
    quantity: int = Field(gt=0, le=1000)
    unit_price_cents: int = Field(ge=0)


class OrderCreate(BaseModel):
    customer_id: str = Field(min_length=1, max_length=128)
    items: list[OrderItemIn] = Field(min_length=1)


class OrderItemOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    sku: str
    quantity: int
    unit_price_cents: int


class OrderOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    customer_id: str
    status: str
    total_cents: int
    created_at: datetime
    items: list[OrderItemOut]

=== FILE: orders-api/app/inventory_client.py ===
from typing import Any
from uuid import UUID

import httpx


class InventoryRejected(Exception):
    """inventory-api answered with a business-level rejection (404/409/422)."""

    def __init__(self, status_code: int, detail: Any) -> None:
        self.status_code = status_code
        self.detail = detail
        super().__init__(f"inventory rejected request ({status_code}): {detail}")


class InventoryUnavailable(Exception):
    """inventory-api could not be reached or returned an unexpected status."""


def _safe_json(response: httpx.Response) -> Any:
    try:
        return response.json()
    except ValueError:
        return response.text


class InventoryClient:
    def __init__(self, base_url: str, timeout: float) -> None:
        self._client = httpx.AsyncClient(
            base_url=base_url.rstrip("/"),
            timeout=httpx.Timeout(timeout),
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    async def reserve(self, order_id: UUID, items: list[dict[str, Any]]) -> dict[str, Any]:
        payload = {
            "order_id": str(order_id),
            "items": [{"sku": i["sku"], "quantity": i["quantity"]} for i in items],
        }
        try:
            response = await self._client.post("/inventory/reservations", json=payload)
        except httpx.HTTPError as exc:  # connect/read/timeout errors
            raise InventoryUnavailable(str(exc)) from exc

        if response.status_code in (200, 201):
            return response.json()
        if response.status_code in (404, 409, 422):
            raise InventoryRejected(response.status_code, _safe_json(response))
        raise InventoryUnavailable(
            f"unexpected status {response.status_code}: {_safe_json(response)}"
        )

    async def release(self, order_id: UUID) -> None:
        """Best-effort compensation; never raises."""
        try:
            await self._client.delete(f"/inventory/reservations/{order_id}")
        except httpx.HTTPError:
            pass

=== FILE: orders-api/app/routers/__init__.py ===
"""HTTP routers for orders-api."""

=== FILE: orders-api/app/routers/health.py ===
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from ..db import get_session

router = APIRouter(tags=["health"])


@router.get("/healthz")
async def healthz() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/readyz")
async def readyz(session: AsyncSession = Depends(get_session)) -> dict[str, str]:
    try:
        await session.execute(text("SELECT 1"))
    except Exception as exc:  # pragma: no cover - defensive
        raise HTTPException(status_code=503, detail="database unavailable") from exc
    return {"status": "ready"}

=== FILE: orders-api/app/routers/orders.py ===
import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..db import get_session
from ..inventory_client import (
    InventoryClient,
    InventoryRejected,
    InventoryUnavailable,
)
from ..models import Order, OrderItem
from ..schemas import OrderCreate, OrderOut

router = APIRouter()


def get_inventory_client(request: Request) -> InventoryClient:
    return request.app.state.inventory


SessionDep = Annotated[AsyncSession, Depends(get_session)]
InventoryDep = Annotated[InventoryClient, Depends(get_inventory_client)]


@router.post("", response_model=OrderOut, status_code=status.HTTP_201_CREATED)
async def create_order(
    payload: OrderCreate,
    session: SessionDep,
    inventory: InventoryDep,
) -> Order:
    order_id = uuid.uuid4()
    items = [item.model_dump() for item in payload.items]
    total_cents = sum(i["quantity"] * i["unit_price_cents"] for i in items)

    # 1. Reserve stock first (idempotent on order_id).
    try:
        await inventory.reserve(order_id, items)
    except InventoryRejected as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"message": "inventory reservation rejected", "inventory": exc.detail},
        ) from exc
    except InventoryUnavailable as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="inventory service unavailable",
        ) from exc

    # 2. Persist the order.
    order = Order(
        id=order_id,
        customer_id=payload.customer_id,
        status="confirmed",
        total_cents=total_cents,
        items=[OrderItem(**item) for item in items],
    )
    session.add(order)
    try:
        await session.commit()
    except Exception as exc:
        await session.rollback()
        await inventory.release(order_id)  # compensate
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="failed to persist order",
        ) from exc

    result = await session.execute(select(Order).where(Order.id == order_id))
    return result.scalar_one()


@router.get("", response_model=list[OrderOut])
async def list_orders(
    session: SessionDep,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> list[Order]:
    result = await session.execute(
        select(Order).order_by(Order.created_at.desc()).limit(limit).offset(offset)
    )
    return list(result.scalars().all())


@router.get("/{order_id}", response_model=OrderOut)
async def get_order(order_id: uuid.UUID, session: SessionDep) -> Order:
    result = await session.execute(select(Order).where(Order.id == order_id))
    order = result.scalar_one_or_none()
    if order is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="order not found")
    return order

=== FILE: orders-api/app/main.py ===
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI

from .config import settings
from .db import engine, init_db
from .inventory_client import InventoryClient
from .routers import health, orders

logging.basicConfig(level=settings.log_level)
logger = logging.getLogger("orders-api")


@asynccontextmanager
async def lifespan(app: FastAPI):
    await init_db()
    app.state.inventory = InventoryClient(
        settings.inventory_api_url, settings.inventory_timeout_seconds
    )
    logger.info("orders-api started (inventory=%s)", settings.inventory_api_url)
    try:
        yield
    finally:
        await app.state.inventory.aclose()
        await engine.dispose()


app = FastAPI(title="orders-api", version="1.0.0", lifespan=lifespan)

app.include_router(health.router)
app.include_router(orders.router, prefix="/orders", tags=["orders"])

=== FILE: inventory-api/requirements.txt ===
fastapi==0.115.0
uvicorn[standard]==0.30.6
sqlalchemy[asyncio]==2.0.35
asyncpg==0.29.0
pydantic==2.9.2
pydantic-settings==2.5.2

=== FILE: inventory-api/Dockerfile ===
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

RUN apt-get update \
    && apt-get install -y --no-install-recommends curl \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app

RUN useradd --create-home --uid 10001 appuser \
    && chown -R appuser:appuser /app
USER appuser

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=3s --start-period=10s --retries=3 \
    CMD curl -fsS http://localhost:8000/healthz || exit 1

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]

=== FILE: inventory-api/.dockerignore ===
__pycache__/
*.py[cod]
.venv/
.env
.pytest_cache/
.mypy_cache/
.git/
*.md

=== FILE: inventory-api/app/__init__.py ===
"""inventory-api application package."""

=== FILE: inventory-api/app/config.py ===
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "postgresql+asyncpg://inventory:inventory@localhost:5433/inventory"
    log_level: str = "INFO"


settings = Settings()

=== FILE: inventory-api/app/db.py ===
from collections.abc import AsyncIterator

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase

from .config import settings

engine = create_async_engine(settings.database_url, pool_pre_ping=True, future=True)

SessionLocal = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)


class Base(DeclarativeBase):
    pass


async def get_session() -> AsyncIterator[AsyncSession]:
    async with SessionLocal() as session:
        yield session


async def init_db() -> None:
    # Demo convenience: create tables on startup. Use Alembic in production.
    from . import models  # noqa: F401  (register mappers)

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

=== FILE: inventory-api/app/models.py ===
import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Integer, String, func
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base


class InventoryItem(Base):
    __tablename__ = "inventory_items"

    sku: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    quantity_available: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    quantity_reserved: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    unit_price_cents: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )


class Reservation(Base):
    __tablename__ = "reservations"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    order_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), unique=True, index=True, nullable=False
    )
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="reserved")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    lines: Mapped[list["ReservationLine"]] = relationship(
        back_populates="reservation",
        cascade="all, delete-orphan",
        lazy="selectin",
    )


class ReservationLine(Base):
    __tablename__ = "reservation_lines"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    reservation_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("reservations.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    sku: Mapped[str] = mapped_column(String(64), nullable=False)
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)

    reservation: Mapped[Reservation] = relationship(back_populates="lines")

=== FILE: inventory-api/app/schemas.py ===
from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class InventoryItemIn(BaseModel):
    name: str = Field(default="", max_length=255)
    quantity_available: int = Field(ge=0)
    unit_price_cents: int = Field(ge=0)


class InventoryItemOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    sku: str
    name: str
    quantity_available: int
    quantity_reserved: int
    unit_price_cents: int


class ReservationItemIn(BaseModel):
    sku: str = Field(min_length=1, max_length=64)
    quantity: int = Field(gt=0, le=1000)


class ReservationIn(BaseModel):
    order_id: UUID
    items: list[ReservationItemIn] = Field(min_length=1)


class ReservationLineOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    sku: str
    quantity: int


class ReservationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    order_id: UUID
    status: str
    created_at: datetime
    lines: list[ReservationLineOut]

=== FILE: inventory-api/app/routers/__init__.py ===
"""HTTP routers for inventory-api."""

=== FILE: inventory-api/app/routers/health.py ===
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from ..db import get_session

router = APIRouter(tags=["health"])


@router.get("/healthz")
async def healthz() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/readyz")
async def readyz(session: AsyncSession = Depends(get_session)) -> dict[str, str]:
    try:
        await session.execute(text("SELECT 1"))
    except Exception as exc:  # pragma: no cover - defensive
        raise HTTPException(status_code=503, detail="database unavailable") from exc
    return {"status": "ready"}

=== FILE: inventory-api/app/routers/inventory.py ===
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..db import get_session
from ..models import InventoryItem, Reservation, ReservationLine
from ..schemas import (
    InventoryItemIn,
    InventoryItemOut,
    ReservationIn,
    ReservationOut,
)

router = APIRouter(prefix="/inventory", tags=["inventory"])

SessionDep = Annotated[AsyncSession, Depends(get_session)]


@router.get("", response_model=list[InventoryItemOut])
async def list_items(
    session: SessionDep,
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
) -> list[InventoryItem]:
    result = await session.execute(
        select(InventoryItem).order_by(InventoryItem.sku).limit(limit).offset(offset)
    )
    return list(result.scalars().all())


# --- Reservations (declared before /{sku} so the literal path wins) ---------


@router.post(
    "/reservations",
    response_model=ReservationOut,
    status_code=status.HTTP_201_CREATED,
)
async def create_reservation(payload: ReservationIn, session: SessionDep) -> Reservation:
    # Idempotency: a retry for the same order returns the existing reservation.
    existing = await session.scalar(
        select(Reservation).where(Reservation.order_id == payload.order_id)
    )
    if existing is not None:
        return existing

    requested: dict[str, int] = {}
    for line in payload.items:
        requested[line.sku] = requested.get(line.sku, 0) + line.quantity

    skus = sorted(requested)
    rows = (
        await session.execute(
            select(InventoryItem)
            .where(InventoryItem.sku.in_(skus))
            .order_by(InventoryItem.sku)
            .with_for_update()
        )
    ).scalars().all()
    by_sku = {row.sku: row for row in rows}

    missing = [sku for sku in skus if sku not in by_sku]
    if missing:
        await session.rollback()
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"message": "unknown sku", "skus": missing},
        )

    for sku, quantity in requested.items():
        item = by_sku[sku]
        if item.quantity_available < quantity:
            await session.rollback()
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={
                    "message": "insufficient stock",
                    "sku": sku,
                    "available": item.quantity_available,
                    "requested": quantity,
                },
            )

    for sku, quantity in requested.items():
        item = by_sku[sku]
        item.quantity_available -= quantity
        item.quantity_reserved += quantity

    reservation = Reservation(
        order_id=payload.order_id,
        status="reserved",
        lines=[
            ReservationLine(sku=sku, quantity=quantity)
            for sku, quantity in requested.items()
        ],
    )
    session.add(reservation)
    await session.commit()

    result = await session.execute(
        select(Reservation).where(Reservation.id == reservation.id)
    )
    return result.scalar_one()


@router.delete("/reservations/{order_id}", status_code=status.HTTP_204_NO_CONTENT)
async def release_reservation(order_id: UUID, session: SessionDep) -> None:
    reservation = await session.scalar(
        select(Reservation)
        .where(Reservation.order_id == order_id)
        .with_for_update()
    )
    if reservation is None or reservation.status == "released":
        return None

    skus = sorted({line.sku for line in reservation.lines})
    rows = (
        await session.execute(
            select(InventoryItem)
            .where(InventoryItem.sku.in_(skus))
            .order_by(InventoryItem.sku)
            .with_for_update()
        )
    ).scalars().all()
    by_sku = {row.sku: row for row in rows}

    for line in reservation.lines:
        item = by_sku.get(line.sku)
        if item is None:
            continue
        item.quantity_available += line.quantity
        item.quantity_reserved = max(0, item.quantity_reserved - line.quantity)

    reservation.status = "released"
    await session.commit()
    return None


# --- Item CRUD --------------------------------------------------------------


@router.get("/{sku}", response_model=InventoryItemOut)
async def get_item(sku: str, session: SessionDep) -> InventoryItem:
    item = await session.get(InventoryItem, sku)
    if item is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="sku not found")
    return item


@router.put("/{sku}", response_model=InventoryItemOut)
async def upsert_item(
    sku: str, payload: InventoryItemIn, session: SessionDep
) -> InventoryItem:
    item = await session.get(InventoryItem, sku)
    if item is None:
        item = InventoryItem(sku=sku, **payload.model_dump())
        session.add(item)
    else:
        item.name = payload.name
        item.quantity_available = payload.quantity_available
        item.unit_price_cents = payload.unit_price_cents

    await session.commit()
    await session.refresh(item)
    return item

=== FILE: inventory-api/app/main.py ===
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI

from .config import settings
from .db import engine, init_db
from .routers import health, inventory

logging.basicConfig(level=settings.log_level)
logger = logging.getLogger("inventory-api")


@asynccontextmanager
async def lifespan(app: FastAPI):
    await init_db()
    logger.info("inventory-api started")
    try:
        yield
    finally:
        await engine.dispose()


app = FastAPI(title="inventory-api", version="1.0.0", lifespan=lifespan)

app.include_router(health.router)
app.include_router(inventory.router)

=== FILE: k8s/namespace.yaml ===
apiVersion: v1
kind: Namespace
metadata:
  name: shop
  labels:
    app.kubernetes.io/part-of: shop

=== FILE: k8s/postgres-orders.yaml ===
apiVersion: v1
kind: Secret
metadata:
  name: orders-db
  namespace: shop
type: Opaque
stringData:
  POSTGRES_USER: orders
  POSTGRES_PASSWORD: change-me-orders
  POSTGRES_DB: orders
  DATABASE_URL: postgresql+asyncpg://orders:change-me-orders@orders-db:5432/orders
---
apiVersion: v1
kind: Service
metadata:
  name: orders-db
  namespace: shop
  labels:
    app: orders-db
spec:
  clusterIP: None
  selector:
    app: orders-db
  ports:
    - name: postgres
      port: 5432
      targetPort: 5432
---
apiVersion: apps/v1
kind: StatefulSet
metadata:
  name: orders-db
  namespace: shop
  labels:
    app: orders-db
spec:
  serviceName: orders-db
  replicas: 1
  selector:
    matchLabels:
      app: orders-db
  template:
    metadata:
      labels:
        app: orders-db
    spec:
      containers:
        - name: postgres
          image: postgres:16-alpine
          ports:
            - name: postgres
              containerPort: 5432
          envFrom:
            - secretRef:
                name: orders-db
          env:
            - name: PGDATA
              value: /var/lib/postgresql/data/pgdata
          volumeMounts:
            - name: data
              mountPath: /var/lib/postgresql/data
          readinessProbe:
            exec:
              command: ["pg_isready", "-U", "orders", "-d", "orders"]
            initialDelaySeconds: 5
            periodSeconds: 5
          livenessProbe:
            exec:
              command: ["pg_isready", "-U", "orders", "-d", "orders"]
            initialDelaySeconds: 30
            periodSeconds: 20
          resources:
            requests:
              cpu: 100m
              memory: 256Mi
            limits:
              cpu: 500m
              memory: 512Mi
  volumeClaimTemplates:
    - metadata:
        name: data
      spec:
        accessModes: ["ReadWriteOnce"]
        resources:
          requests:
            storage: 1Gi

=== FILE: k8s/postgres-inventory.yaml ===
apiVersion: v1
kind: Secret
metadata:
  name: inventory-db
  namespace: shop
type: Opaque
stringData:
  POSTGRES_USER: inventory
  POSTGRES_PASSWORD: change-me-inventory
  POSTGRES_DB: inventory
  DATABASE_URL: postgresql+asyncpg://inventory:change-me-inventory@inventory-db:5432/inventory
---
apiVersion: v1
kind: Service
metadata:
  name: inventory-db
  namespace: shop
  labels:
    app: inventory-db
spec:
  clusterIP: None
  selector:
    app: inventory-db
  ports:
    - name: postgres
      port: 5432
      targetPort: 5432
---
apiVersion: apps/v1
kind: StatefulSet
metadata:
  name: inventory-db
  namespace: shop
  labels:
    app: inventory-db
spec:
  serviceName: inventory-db
  replicas: 1
  selector:
    matchLabels:
      app: inventory-db
  template:
    metadata:
      labels:
        app: inventory-db
    spec:
      containers:
        - name: postgres
          image: postgres:16-alpine
          ports:
            - name: postgres
              containerPort: 5432
          envFrom:
            - secretRef:
                name: inventory-db
          env:
            - name: PGDATA
              value: /var/lib/postgresql/data/pgdata
          volumeMounts:
            - name: data
              mountPath: /var/lib/postgresql/data
          readinessProbe:
            exec:
              command: ["pg_isready", "-U", "inventory", "-d", "inventory"]
            initialDelaySeconds: 5
            periodSeconds: 5
          livenessProbe:
            exec:
              command: ["pg_isready", "-U", "inventory", "-d", "inventory"]
            initialDelaySeconds: 30
            periodSeconds: 20
          resources:
            requests:
              cpu: 100m
              memory: 256Mi
            limits:
              cpu: 500m
              memory: 512Mi
  volumeClaimTemplates:
    - metadata:
        name: data
      spec:
        accessModes: ["ReadWriteOnce"]
        resources:
          requests:
            storage: 1Gi

=== FILE: k8s/inventory-api.yaml ===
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
  template:
    metadata:
      labels:
        app: inventory-api
    spec:
      securityContext:
        runAsNonRoot: true
        runAsUser: 10001
      containers:
        - name: inventory-api
          image: ghcr.io/example/inventory-api:1.0.0
          imagePullPolicy: IfNotPresent
          ports:
            - name: http
              containerPort: 8000
          env:
            - name: DATABASE_URL
              valueFrom:
                secretKeyRef:
                  name: inventory-db
                  key: DATABASE_URL
            - name: LOG_LEVEL
              value: INFO
          readinessProbe:
            httpGet:
              path: /readyz
              port: http
            initialDelaySeconds: 5
            periodSeconds: 10
          livenessProbe:
            httpGet:
              path: /healthz
              port: http
            initialDelaySeconds: 15
            periodSeconds: 20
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
---
apiVersion: v1
kind: Service
metadata:
  name: inventory-api
  namespace: shop
  labels:
    app: inventory-api
spec:
  selector:
    app: inventory-api
  ports:
    - name: http
      port: 8000
      targetPort: http

=== FILE: k8s/orders-api.yaml ===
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
  template:
    metadata:
      labels:
        app: orders-api
    spec:
      securityContext:
        runAsNonRoot: true
        runAsUser: 10001
      containers:
        - name: orders-api
          image: ghcr.io/example/orders-api:1.0.0
          imagePullPolicy: IfNotPresent
          ports:
            - name: http
              containerPort: 8000
          env:
            - name: DATABASE_URL
              valueFrom:
                secretKeyRef:
                  name: orders-db
                  key: DATABASE_URL
            - name: INVENTORY_API_URL
              value: http://inventory-api.shop.svc.cluster.local:8000
            - name: INVENTORY_TIMEOUT_SECONDS
              value: "5"
            - name: LOG_LEVEL
              value: INFO
          readinessProbe:
            httpGet:
              path: /readyz
              port: http
            initialDelaySeconds: 5
            periodSeconds: 10
          livenessProbe:
            httpGet:
              path: /healthz
              port: http
            initialDelaySeconds: 15
            periodSeconds: 20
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
---
apiVersion: v1
kind: Service
metadata:
  name: orders-api
  namespace: shop
  labels:
    app: orders-api
spec:
  selector:
    app: orders-api
  ports:
    - name: http
      port: 8000
      targetPort: http

=== FILE: k8s/ingress.yaml ===
apiVersion: networking.k8s.io/v1
kind: Ingress
metadata:
  name: shop
  namespace: shop
  annotations:
    nginx.ingress.kubernetes.io/rewrite-target: /
spec:
  ingressClassName: nginx
  rules:
    - host: shop.example.com
      http:
        paths:
          - path: /orders
            pathType: Prefix
            backend:
              service:
                name: orders-api
                port:
                  number: 8000
          - path: /inventory
            pathType: Prefix
            backend:
              service:
                name: inventory-api
                port:
                  number: 8000
```
### Service Design & Order Flow

The system splits responsibilities cleanly: orders-api owns order persistence and orchestrates the reservation call, while inventory-api manages stock levels and reservations. The order flow is designed to be safe under retries and failures.

- **Reservation-first pattern** — orders-api generates an order UUID upfront and calls inventory-api to reserve stock before persisting the order. This prevents overselling.
- **Idempotent reservations** — inventory-api treats the order UUID as an idempotency key. If the same order_id arrives again, it returns the existing reservation instead of double-reserving.
- **Compensation on failure** — if orders-api fails to persist the order after a successful reservation, it calls `DELETE /inventory/reservations/{order_id}` to release the stock.
- **Row-level locking** — inventory-api uses `SELECT ... FOR UPDATE` on SKU rows during reservation and release, ensuring consistent stock counts under concurrent requests.
- **Health endpoints** — both services expose `/healthz` for liveness and `/readyz` for readiness, with the latter checking database connectivity.
- **Kubernetes-ready** — manifests include separate PostgreSQL StatefulSets, Deployments with readiness/liveness probes, and an Ingress routing `/orders` and `/inventory` to the respective services.
---

**Optimization Tip:** The Kubernetes manifests use placeholder image names (`ghcr.io/example/...`) and plaintext secrets. You can replace these with your actual registry paths and use Sealed Secrets or External Secrets for production. Also, the schema is created via `create_all` at startup — consider switching to Alembic migrations for production.