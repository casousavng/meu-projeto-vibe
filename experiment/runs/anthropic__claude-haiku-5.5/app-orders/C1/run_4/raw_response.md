=== FILE: README.md ===
```markdown
# Orders / Inventory sample system

Two FastAPI microservices backed by PostgreSQL:

- **inventory-api** owns stock levels and reservations (`items`, `reservations`).
- **orders-api** persists orders (`orders`, `order_items`) and calls inventory-api over HTTP to reserve stock for each line. If any line cannot be reserved, it releases the reservations it already made (compensation).

Reservation IDs are deterministic (`<order_id>:<sku>`), so retries are idempotent on both sides.

## Build images

```bash
docker build -t orders-api:latest ./orders-api
docker build -t inventory-api:latest ./inventory-api
```

For kind: `kind load docker-image orders-api:latest inventory-api:latest`
For minikube: `minikube image load orders-api:latest inventory-api:latest`

## Deploy

Edit the `CHANGE_ME` passwords in `k8s/secrets.yaml` first (the password must match in all three secrets), then:

```bash
kubectl apply -k k8s/
kubectl -n shop rollout status statefulset/postgres
kubectl -n shop rollout status deployment/inventory-api
kubectl -n shop rollout status deployment/orders-api
```

## Try it

```bash
# Seed inventory
kubectl -n shop port-forward svc/inventory-api 8081:8000 &
curl -s -X POST localhost:8081/v1/items -H 'Content-Type: application/json' \
  -d '{"sku":"WIDGET-1","name":"Widget","quantity":5}'

# Place an order
kubectl -n shop port-forward svc/orders-api 8080:8000 &
curl -s -X POST localhost:8080/v1/orders -H 'Content-Type: application/json' \
  -d '{"items":[{"sku":"WIDGET-1","quantity":2}]}'

# Overdraw -> 409, and nothing stays reserved
curl -s -X POST localhost:8080/v1/orders -H 'Content-Type: application/json' \
  -d '{"items":[{"sku":"WIDGET-1","quantity":99}]}'

curl -s localhost:8081/v1/items/WIDGET-1
```

## Notes

- Schema is created at startup with `create_all`. For production, replace this with Alembic migrations.
- The demo uses one PostgreSQL instance and one role for both databases. In production, use separate roles and a managed database.
- Orders that end up `FAILED` with `RELEASE_FAILED` lines need reconciliation. A production system would add a retry worker or outbox for compensations.
```

=== FILE: inventory-api/requirements.txt ===
```text
fastapi==0.115.0
uvicorn[standard]==0.30.6
SQLAlchemy==2.0.35
psycopg[binary]==3.2.1
pydantic==2.9.2
pydantic-settings==2.5.2
```

=== FILE: inventory-api/Dockerfile ===
```dockerfile
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

RUN groupadd --system app \
 && useradd --system --gid app --uid 10001 --no-create-home app

COPY requirements.txt .
RUN pip install -r requirements.txt

COPY app ./app

USER 10001
EXPOSE 8000

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
```

=== FILE: inventory-api/app/__init__.py ===
```python
```

=== FILE: inventory-api/app/config.py ===
```python
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "postgresql+psycopg://shop:shop@localhost:5432/inventory"


settings = Settings()
```

=== FILE: inventory-api/app/db.py ===
```python
from collections.abc import Iterator

from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.config import settings

engine = create_engine(
    settings.database_url,
    pool_pre_ping=True,
    pool_size=5,
    max_overflow=10,
)
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


class Base(DeclarativeBase):
    pass


def get_db() -> Iterator[Session]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
```

=== FILE: inventory-api/app/models.py ===
```python
import datetime as dt

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Integer, String, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base

RESERVATION_ACTIVE = "ACTIVE"
RESERVATION_RELEASED = "RELEASED"


class Item(Base):
    __tablename__ = "items"
    __table_args__ = (
        CheckConstraint("quantity_available >= 0", name="ck_items_quantity_non_negative"),
    )

    sku: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    quantity_available: Mapped[int] = mapped_column(Integer, nullable=False)
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class Reservation(Base):
    __tablename__ = "reservations"

    reservation_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    sku: Mapped[str] = mapped_column(String(64), ForeignKey("items.sku"), nullable=False, index=True)
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
```

=== FILE: inventory-api/app/schemas.py ===
```python
from pydantic import BaseModel, ConfigDict, Field


class ItemCreate(BaseModel):
    sku: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")
    name: str = Field(min_length=1, max_length=255)
    quantity: int = Field(ge=0)


class ItemOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    sku: str
    name: str
    quantity_available: int


class ReservationCreate(BaseModel):
    reservation_id: str = Field(min_length=1, max_length=128)
    sku: str = Field(min_length=1, max_length=64)
    quantity: int = Field(gt=0)


class ReservationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    reservation_id: str
    sku: str
    quantity: int
    status: str
```

=== FILE: inventory-api/app/main.py ===
```python
import logging
import time
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, HTTPException, Response, status
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from app.db import Base, engine, get_db
from app.models import RESERVATION_ACTIVE, RESERVATION_RELEASED, Item, Reservation
from app.schemas import ItemCreate, ItemOut, ReservationCreate, ReservationOut

logger = logging.getLogger("inventory-api")


def init_schema(retries: int = 30, delay: float = 2.0) -> None:
    """Create tables, retrying while PostgreSQL is still starting."""
    for attempt in range(1, retries + 1):
        try:
            Base.metadata.create_all(bind=engine)
            return
        except SQLAlchemyError:
            if attempt == retries:
                raise
            logger.warning("database not ready (attempt %d/%d), retrying", attempt, retries)
            time.sleep(delay)


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_schema()
    yield
    engine.dispose()


app = FastAPI(title="inventory-api", version="1.0.0", lifespan=lifespan)


def _ensure_same_request(existing: Reservation, payload: ReservationCreate) -> None:
    if existing.sku != payload.sku or existing.quantity != payload.quantity:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "reservation_id already used with a different sku/quantity",
        )


@app.get("/healthz")
def healthz() -> dict:
    return {"status": "ok"}


@app.get("/readyz")
def readyz(db: Session = Depends(get_db)) -> dict:
    try:
        db.execute(text("SELECT 1"))
    except SQLAlchemyError as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "database unavailable") from exc
    return {"status": "ready"}


@app.post("/v1/items", status_code=status.HTTP_201_CREATED, response_model=ItemOut)
def create_item(payload: ItemCreate, db: Session = Depends(get_db)) -> Item:
    if db.get(Item, payload.sku) is not None:
        raise HTTPException(status.HTTP_409_CONFLICT, f"SKU {payload.sku} already exists")
    item = Item(sku=payload.sku, name=payload.name, quantity_available=payload.quantity)
    db.add(item)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, f"SKU {payload.sku} already exists")
    db.refresh(item)
    return item


@app.get("/v1/items", response_model=list[ItemOut])
def list_items(db: Session = Depends(get_db)) -> list[Item]:
    return list(db.scalars(select(Item).order_by(Item.sku)).all())


@app.get("/v1/items/{sku}", response_model=ItemOut)
def get_item(sku: str, db: Session = Depends(get_db)) -> Item:
    item = db.get(Item, sku)
    if item is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"unknown SKU {sku}")
    return item


@app.post("/v1/reservations", status_code=status.HTTP_201_CREATED, response_model=ReservationOut)
def reserve(
    payload: ReservationCreate,
    response: Response,
    db: Session = Depends(get_db),
) -> Reservation:
    """Reserve stock. Idempotent on reservation_id: a repeat returns 200 with the existing reservation."""
    existing = db.get(Reservation, payload.reservation_id)
    if existing is not None:
        _ensure_same_request(existing, payload)
        response.status_code = status.HTTP_200_OK
        return existing

    # Row lock serialises concurrent reservations for the same SKU.
    item = db.scalar(select(Item).where(Item.sku == payload.sku).with_for_update())
    if item is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"unknown SKU {payload.sku}")
    if item.quantity_available < payload.quantity:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            f"insufficient stock for {payload.sku}: available={item.quantity_available}",
        )

    item.quantity_available -= payload.quantity
    reservation = Reservation(
        reservation_id=payload.reservation_id,
        sku=payload.sku,
        quantity=payload.quantity,
        status=RESERVATION_ACTIVE,
    )
    db.add(reservation)
    try:
        db.commit()
    except IntegrityError:
        # Lost a race with an identical concurrent request: return the winner's record.
        db.rollback()
        existing = db.get(Reservation, payload.reservation_id)
        if existing is None:
            raise
        _ensure_same_request(existing, payload)
        response.status_code = status.HTTP_200_OK
        return existing

    db.refresh(reservation)
    return reservation


@app.delete("/v1/reservations/{reservation_id}", status_code=status.HTTP_204_NO_CONTENT)
def release(reservation_id: str, db: Session = Depends(get_db)) -> Response:
    """Release a reservation and return stock. Idempotent."""
    reservation = db.scalar(
        select(Reservation).where(Reservation.reservation_id == reservation_id).with_for_update()
    )
    if reservation is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "reservation not found")

    if reservation.status == RESERVATION_ACTIVE:
        item = db.scalar(select(Item).where(Item.sku == reservation.sku).with_for_update())
        if item is not None:
            item.quantity_available += reservation.quantity
        reservation.status = RESERVATION_RELEASED
        db.commit()
    else:
        db.rollback()

    return Response(status_code=status.HTTP_204_NO_CONTENT)
```

=== FILE: orders-api/requirements.txt ===
```text
fastapi==0.115.0
uvicorn[standard]==0.30.6
SQLAlchemy==2.0.35
psycopg[binary]==3.2.1
pydantic==2.9.2
pydantic-settings==2.5.2
httpx==0.27.2
```

=== FILE: orders-api/Dockerfile ===
```dockerfile
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

RUN groupadd --system app \
 && useradd --system --gid app --uid 10001 --no-create-home app

COPY requirements.txt .
RUN pip install -r requirements.txt

COPY app ./app

USER 10001
EXPOSE 8000

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
```

=== FILE: orders-api/app/__init__.py ===
```python
```

=== FILE: orders-api/app/config.py ===
```python
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "postgresql+psycopg://shop:shop@localhost:5432/orders"
    inventory_base_url: str = "http://localhost:8001"
    inventory_timeout_seconds: float = 3.0


settings = Settings()
```

=== FILE: orders-api/app/db.py ===
```python
from collections.abc import Iterator

from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.config import settings

engine = create_engine(
    settings.database_url,
    pool_pre_ping=True,
    pool_size=5,
    max_overflow=10,
)
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


class Base(DeclarativeBase):
    pass


def get_db() -> Iterator[Session]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
```

=== FILE: orders-api/app/models.py ===
```python
import datetime as dt
import uuid

from sqlalchemy import DateTime, ForeignKey, Integer, String, Text, Uuid, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base


class OrderStatus:
    PENDING = "PENDING"
    CONFIRMED = "CONFIRMED"
    REJECTED = "REJECTED"  # inventory said no (insufficient stock / unknown SKU)
    FAILED = "FAILED"      # inventory unreachable or errored


class LineStatus:
    PENDING = "PENDING"
    RESERVED = "RESERVED"
    RELEASED = "RELEASED"
    RELEASE_FAILED = "RELEASE_FAILED"  # needs reconciliation
    SKIPPED = "SKIPPED"                # never attempted


class Order(Base):
    __tablename__ = "orders"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    failure_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    items: Mapped[list["OrderItem"]] = relationship(
        back_populates="order",
        cascade="all, delete-orphan",
        order_by="OrderItem.id",
        lazy="selectin",
    )


class OrderItem(Base):
    __tablename__ = "order_items"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    order_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("orders.id", ondelete="CASCADE"), index=True, nullable=False
    )
    sku: Mapped[str] = mapped_column(String(64), nullable=False)
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    line_status: Mapped[str] = mapped_column(String(16), nullable=False)

    order: Mapped[Order] = relationship(back_populates="items")
```

=== FILE: orders-api/app/schemas.py ===
```python
import datetime as dt
import uuid

from pydantic import BaseModel, ConfigDict, Field, model_validator


class OrderLineIn(BaseModel):
    sku: str = Field(min_length=1, max_length=64)
    quantity: int = Field(gt=0, le=1000)


class OrderCreate(BaseModel):
    items: list[OrderLineIn] = Field(min_length=1, max_length=50)

    @model_validator(mode="after")
    def _unique_skus(self) -> "OrderCreate":
        skus = [line.sku for line in self.items]
        if len(skus) != len(set(skus)):
            raise ValueError("duplicate SKUs in order; combine quantities into one line")
        return self


class OrderItemOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    sku: str
    quantity: int
    line_status: str


class OrderOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    status: str
    failure_reason: str | None
    created_at: dt.datetime
    items: list[OrderItemOut]
```

=== FILE: orders-api/app/inventory_client.py ===
```python
import logging

import httpx

logger = logging.getLogger("orders-api.inventory")


class InventoryError(Exception):
    """Base class for failures talking to inventory-api."""


class InsufficientStock(InventoryError):
    """Inventory answered 409: not enough stock (business rejection)."""


class UnknownSku(InventoryError):
    """Inventory answered 404 for the SKU (business rejection)."""


class InventoryUnavailable(InventoryError):
    """Timeout, connection error, or 5xx from inventory-api (technical failure)."""


def _detail(resp: httpx.Response, default: str) -> str:
    try:
        return str(resp.json()["detail"])
    except Exception:
        return default


class InventoryClient:
    def __init__(self, base_url: str, timeout: float) -> None:
        # Retries apply only to connection establishment, so a POST is never
        # replayed after a timeout that may have reached the server.
        self._http = httpx.Client(
            base_url=base_url,
            timeout=httpx.Timeout(timeout),
            transport=httpx.HTTPTransport(retries=2),
            headers={"Accept": "application/json", "User-Agent": "orders-api/1.0"},
        )

    def reserve(self, reservation_id: str, sku: str, quantity: int) -> None:
        try:
            resp = self._http.post(
                "/v1/reservations",
                json={"reservation_id": reservation_id, "sku": sku, "quantity": quantity},
            )
        except httpx.HTTPError as exc:
            raise InventoryUnavailable(f"reserve {sku}: {exc}") from exc

        if resp.status_code in (200, 201):
            return
        if resp.status_code == 409:
            raise InsufficientStock(_detail(resp, f"insufficient stock for {sku}"))
        if resp.status_code == 404:
            raise UnknownSku(f"unknown SKU {sku}")
        raise InventoryUnavailable(f"reserve {sku}: HTTP {resp.status_code}")

    def release(self, reservation_id: str) -> None:
        try:
            resp = self._http.delete(f"/v1/reservations/{reservation_id}")
        except httpx.HTTPError as exc:
            raise InventoryUnavailable(f"release {reservation_id}: {exc}") from exc

        # 404 means there is nothing to release, which is fine.
        if resp.status_code in (204, 404):
            return
        raise InventoryUnavailable(f"release {reservation_id}: HTTP {resp.status_code}")

    def close(self) -> None:
        self._http.close()
```

=== FILE: orders-api/app/service.py ===
```python
import logging
import uuid

from sqlalchemy.orm import Session

from app.inventory_client import (
    InventoryClient,
    InventoryError,
    InsufficientStock,
    UnknownSku,
)
from app.models import LineStatus, Order, OrderItem, OrderStatus
from app.schemas import OrderCreate

logger = logging.getLogger("orders-api.service")


def reservation_id_for(order_id: uuid.UUID, sku: str) -> str:
    # Deterministic, so retries and compensations target the same reservation.
    return f"{order_id}:{sku}"


def _compensate(inventory: InventoryClient, order: Order, attempted: int) -> None:
    """Release every reservation that may have been created for this order."""
    for index, line in enumerate(order.items):
        if index >= attempted:
            line.line_status = LineStatus.SKIPPED
            continue
        try:
            inventory.release(reservation_id_for(order.id, line.sku))
            line.line_status = LineStatus.RELEASED
        except InventoryError:
            logger.exception("compensation failed order=%s sku=%s", order.id, line.sku)
            line.line_status = LineStatus.RELEASE_FAILED


def place_order(db: Session, inventory: InventoryClient, payload: OrderCreate) -> Order:
    # Step 1: persist the order as PENDING so there is a durable record even if we crash mid-flow.
    order = Order(
        status=OrderStatus.PENDING,
        items=[
            OrderItem(sku=line.sku, quantity=line.quantity, line_status=LineStatus.PENDING)
            for line in payload.items
        ],
    )
    db.add(order)
    db.commit()

    # Step 2: reserve stock line by line.
    attempted = 0
    try:
        for line in order.items:
            attempted += 1
            inventory.reserve(reservation_id_for(order.id, line.sku), line.sku, line.quantity)
            line.line_status = LineStatus.RESERVED
        order.status = OrderStatus.CONFIRMED

    except (InsufficientStock, UnknownSku) as exc:
        order.status = OrderStatus.REJECTED
        order.failure_reason = str(exc)
        _compensate(inventory, order, attempted)

    except InventoryError as exc:
        order.status = OrderStatus.FAILED
        order.failure_reason = str(exc)
        _compensate(inventory, order, attempted)

    # Step 3: persist the final state.
    db.commit()
    db.refresh(order)
    return order
```

=== FILE: orders-api/app/main.py ===
```python
import logging
import time
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, HTTPException, Request, status
from fastapi.responses import JSONResponse
from sqlalchemy import select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.config import settings
from app.db import Base, engine, get_db
from app.inventory_client import InventoryClient
from app.models import Order, OrderStatus
from app.schemas import OrderCreate, OrderOut
from app.service import place_order

logger = logging.getLogger("orders-api")


def init_schema(retries: int = 30, delay: float = 2.0) -> None:
    for attempt in range(1, retries + 1):
        try:
            Base.metadata.create_all(bind=engine)
            return
        except SQLAlchemyError:
            if attempt == retries:
                raise
            logger.warning("database not ready (attempt %d/%d), retrying", attempt, retries)
            time.sleep(delay)


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_schema()
    app.state.inventory = InventoryClient(
        base_url=settings.inventory_base_url,
        timeout=settings.inventory_timeout_seconds,
    )
    yield
    app.state.inventory.close()
    engine.dispose()


app = FastAPI(title="orders-api", version="1.0.0", lifespan=lifespan)


def get_inventory(request: Request) -> InventoryClient:
    return request.app.state.inventory


@app.get("/healthz")
def healthz() -> dict:
    return {"status": "ok"}


@app.get("/readyz")
def readyz(db: Session = Depends(get_db)) -> dict:
    try:
        db.execute(text("SELECT 1"))
    except SQLAlchemyError as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "database unavailable") from exc
    return {"status": "ready"}


@app.post(
    "/v1/orders",
    response_model=OrderOut,
    status_code=status.HTTP_201_CREATED,
    responses={
        409: {"description": "Rejected: insufficient stock or unknown SKU", "model": OrderOut},
        503: {"description": "Inventory unavailable; order marked FAILED", "model": OrderOut},
    },
)
def create_order(
    payload: OrderCreate,
    db: Session = Depends(get_db),
    inventory: InventoryClient = Depends(get_inventory),
) -> JSONResponse:
    order = place_order(db, inventory, payload)

    if order.status == OrderStatus.CONFIRMED:
        code = status.HTTP_201_CREATED
    elif order.status == OrderStatus.REJECTED:
        code = status.HTTP_409_CONFLICT
    else:
        code = status.HTTP_503_SERVICE_UNAVAILABLE

    body = OrderOut.model_validate(order).model_dump(mode="json")
    return JSONResponse(status_code=code, content=body)


@app.get("/v1/orders/{order_id}", response_model=OrderOut)
def get_order(order_id: str, db: Session = Depends(get_db)) -> Order:
    import uuid

    try:
        parsed = uuid.UUID(order_id)
    except ValueError:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "invalid order id")
    order = db.get(Order, parsed)
    if order is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "order not found")
    return order


@app.get("/v1/orders", response_model=list[OrderOut])
def list_orders(limit: int = 50, db: Session = Depends(get_db)) -> list[Order]:
    limit = max(1, min(limit, 200))
    stmt = select(Order).order_by(Order.created_at.desc()).limit(limit)
    return list(db.scalars(stmt).all())
```

=== FILE: k8s/kustomization.yaml ===
```yaml
apiVersion: kustomize.config.k8s.io/v1beta1
kind: Kustomization

namespace: shop

resources:
  - namespace.yaml
  - secrets.yaml
  - postgres-init-configmap.yaml
  - postgres.yaml
  - inventory-api.yaml
  - orders-api.yaml
```

=== FILE: k8s/namespace.yaml ===
```yaml
apiVersion: v1
kind: Namespace
metadata:
  name: shop
  labels:
    app.kubernetes.io/part-of: shop
```

=== FILE: k8s/secrets.yaml ===
```yaml
# Demo credentials only. Replace CHANGE_ME (same password in all three)
# or manage these with External Secrets / Sealed Secrets in real clusters.
apiVersion: v1
kind: Secret
metadata:
  name: postgres-credentials
  namespace: shop
type: Opaque
stringData:
  password: CHANGE_ME
---
apiVersion: v1
kind: Secret
metadata:
  name: orders-db
  namespace: shop
type: Opaque
stringData:
  DATABASE_URL: postgresql+psycopg://shop:CHANGE_ME@postgres:5432/orders
---
apiVersion: v1
kind: Secret
metadata:
  name: inventory-db
  namespace: shop
type: Opaque
stringData:
  DATABASE_URL: postgresql+psycopg://shop:CHANGE_ME@postgres:5432/inventory
```

=== FILE: k8s/postgres-init-configmap.yaml ===
```yaml
# Runs once, on first start of an empty data directory.
# The official image creates the "orders" DB (POSTGRES_DB) and the "shop" role (POSTGRES_USER).
apiVersion: v1
kind: ConfigMap
metadata:
  name: postgres-init
  namespace: shop
data:
  01-create-inventory-db.sql: |
    CREATE DATABASE inventory OWNER shop;
```

=== FILE: k8s/postgres.yaml ===
```yaml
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
---
apiVersion: apps/v1
kind: StatefulSet
metadata:
  name: postgres
  namespace: shop
  labels:
    app: postgres
spec:
  serviceName: postgres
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
          image: postgres:16.4-alpine
          imagePullPolicy: IfNotPresent
          ports:
            - name: postgres
              containerPort: 5432
          env:
            - name: POSTGRES_USER
              value: shop
            - name: POSTGRES_DB
              value: orders
            - name: POSTGRES_PASSWORD
              valueFrom:
                secretKeyRef:
                  name: postgres-credentials
                  key: password
            - name: PGDATA
              value: /var/lib/postgresql/data/pgdata
          volumeMounts:
            - name: data
              mountPath: /var/lib/postgresql/data
            - name: init
              mountPath: /docker-entrypoint-initdb.d
              readOnly: true
          readinessProbe:
            exec:
              command: ["pg_isready", "-U", "shop", "-d", "orders"]
            initialDelaySeconds: 5
            periodSeconds: 5
          livenessProbe:
            exec:
              command: ["pg_isready", "-U", "shop", "-d", "orders"]
            initialDelaySeconds: 30
            periodSeconds: 10
          resources:
            requests:
              cpu: 100m
              memory: 256Mi
            limits:
              cpu: "1"
              memory: 1Gi
      volumes:
        - name: init
          configMap:
            name: postgres-init
  volumeClaimTemplates:
    - metadata:
        name: data
      spec:
        accessModes: ["ReadWriteOnce"]
        resources:
          requests:
            storage: 5Gi
```

=== FILE: k8s/inventory-api.yaml ===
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
  template:
    metadata:
      labels:
        app: inventory-api
    spec:
      containers:
        - name: inventory-api
          image: inventory-api:latest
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
              memory: 256Mi
          securityContext:
            runAsNonRoot: true
            runAsUser: 10001
            allowPrivilegeEscalation: false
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
  type: ClusterIP
  selector:
    app: inventory-api
  ports:
    - name: http
      port: 8000
      targetPort: http
```

=== FILE: k8s/orders-api.yaml ===
```yaml
apiVersion: v1
kind: ConfigMap
metadata:
  name: orders-api-config
  namespace: shop
data:
  INVENTORY_BASE_URL: http://inventory-api:8000
  INVENTORY_TIMEOUT_SECONDS: "3.0"
---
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
      containers:
        - name: orders-api
          image: orders-api:latest
          imagePullPolicy: IfNotPresent
          ports:
            - name: http
              containerPort: 8000
          envFrom:
            - configMapRef:
                name: orders-api-config
          env:
            - name: DATABASE_URL
              valueFrom:
                secretKeyRef:
                  name: orders-db
                  key: DATABASE_URL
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
              memory: 256Mi
          securityContext:
            runAsNonRoot: true
            runAsUser: 10001
            allowPrivilegeEscalation: false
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
  type: ClusterIP
  selector:
    app: orders-api
  ports:
    - name: http
      port: 8000
      targetPort: http
```