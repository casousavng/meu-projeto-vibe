Here is a complete, runnable two-service system. `orders-api` owns orders, `inventory-api` owns stock; `orders-api` reserves stock over HTTP before persisting, and compensates (releases) on failure.

=== FILE: README.md ===
```markdown
# Commerce: orders-api + inventory-api

Two FastAPI microservices backed by PostgreSQL.

```
                 ┌──────────────────┐        HTTP (reserve/release)
   client ──────▶│   orders-api     │──────────────────────────────┐
                 │  (orders, items) │                              ▼
                 └────────┬─────────┘                    ┌──────────────────┐
                          │ SQLAlchemy                   │  inventory-api   │
                          ▼                              │  (products,stock)│
                   ┌─────────────┐                       └────────┬─────────┘
                   │  PostgreSQL │                                │ SQLAlchemy
                   │ orders +    │◀───────────────────────────────┘
                   │ inventory   │
                   └─────────────┘
```

## Layout

```
.
├── docker-compose.yml          # local dev: postgres + both services
├── postgres/init.sql           # creates the `orders` and `inventory` databases
├── inventory-api/
│   ├── Dockerfile
│   ├── requirements.txt
│   └── app/{main,db,models,schemas}.py
├── orders-api/
│   ├── Dockerfile
│   ├── requirements.txt
│   └── app/{main,db,models,schemas,inventory_client}.py
└── k8s/
    ├── namespace.yaml
    ├── postgres-secret.yaml
    ├── postgres-configmap.yaml
    ├── postgres.yaml
    ├── inventory-api.yaml
    ├── orders-api.yaml
    └── ingress.yaml            # optional
```

## Order flow (POST /orders)

1. For each line item, `orders-api` calls `POST /products/{sku}/reserve` on `inventory-api`.
   The reserve is an atomic `SELECT ... FOR UPDATE` + decrement, so concurrent orders cannot
   oversell.
2. If any reservation fails (404 unknown SKU, 409 insufficient stock, 503 unreachable),
   every already-reserved line is **released** and the request fails. Nothing is persisted.
3. Only after all reservations succeed is the order + its items written to PostgreSQL in a
   single transaction. If that commit fails, reservations are released again.
4. `POST /orders/{id}/cancel` releases the stock and flips the status to `CANCELLED`.

## Local development (Docker Compose)

```bash
docker compose up --build
```

* orders-api  → http://localhost:8000/docs
* inventory-api → http://localhost:8001/docs

Smoke test:

```bash
# inventory-api seeds SKU-WIDGET / SKU-GADGET / SKU-GIZMO on first boot
curl -s localhost:8001/products | jq

curl -s -X POST localhost:8000/orders \
  -H 'content-type: application/json' \
  -d '{"customer_id":"cust-1","items":[{"sku":"SKU-WIDGET","quantity":2}]}' | jq

curl -s localhost:8000/orders | jq
```

## Build & push images

```bash
docker build -t ghcr.io/<you>/inventory-api:1.0.0 ./inventory-api
docker build -t ghcr.io/<you>/orders-api:1.0.0    ./orders-api
docker push ghcr.io/<you>/inventory-api:1.0.0
docker push ghcr.io/<you>/orders-api:1.0.0
```

Edit the `image:` fields in `k8s/inventory-api.yaml` and `k8s/orders-api.yaml` to match.

## Deploy to Kubernetes

```bash
kubectl apply -f k8s/namespace.yaml
kubectl apply -f k8s/postgres-secret.yaml      # CHANGE THE PASSWORD FIRST
kubectl apply -f k8s/postgres-configmap.yaml
kubectl apply -f k8s/postgres.yaml
kubectl wait --for=condition=Ready pod -l app=postgres -n commerce --timeout=180s
kubectl apply -f k8s/inventory-api.yaml
kubectl apply -f k8s/orders-api.yaml
kubectl apply -f k8s/ingress.yaml                # optional
```

Port-forward for a quick check:

```bash
kubectl port-forward -n commerce svc/orders-api 8000:8000
curl -s localhost:8000/readyz
```

## Production notes

* `Base.metadata.create_all` is used for demo convenience — replace with Alembic migrations.
* The Postgres password lives in a `Secret` with literal `DATABASE_URL`s. Use External
  Secrets / Sealed Secrets / a cloud secret manager in real deployments.
* Compensation is best-effort: if a `release` call fails during rollback, the reservation is
  leaked until an operator/reaper fixes it. A transactional outbox or saga log is the
  production-grade answer.
* `readOnlyRootFilesystem: true` is enabled; `/tmp` is an `emptyDir` for anything that needs
  scratch space.
```

=== FILE: docker-compose.yml ===
```yaml
services:
  postgres:
    image: postgres:16-alpine
    environment:
      POSTGRES_USER: postgres
      POSTGRES_PASSWORD: postgres
    ports:
      - "5432:5432"
    volumes:
      - pgdata:/var/lib/postgresql/data
      - ./postgres/init.sql:/docker-entrypoint-initdb.d/init.sql:ro
    healthcheck:
      test: ["CMD-SHELL", "pg_isready -U postgres"]
      interval: 5s
      timeout: 5s
      retries: 10

  inventory-api:
    build: ./inventory-api
    environment:
      DATABASE_URL: postgresql+psycopg2://postgres:postgres@postgres:5432/inventory
      SEED_DEMO_DATA: "true"
    ports:
      - "8001:8000"
    depends_on:
      postgres:
        condition: service_healthy

  orders-api:
    build: ./orders-api
    environment:
      DATABASE_URL: postgresql+psycopg2://postgres:postgres@postgres:5432/orders
      INVENTORY_BASE_URL: http://inventory-api:8000
    ports:
      - "8000:8000"
    depends_on:
      postgres:
        condition: service_healthy
      inventory-api:
        condition: service_started

volumes:
  pgdata:
```

=== FILE: postgres/init.sql ===
```sql
-- Runs once, on first initialisation of the data directory.
-- Each service gets its own database; table names never collide.
CREATE DATABASE orders;
CREATE DATABASE inventory;
```

=== FILE: inventory-api/requirements.txt ===
```text
fastapi==0.115.6
uvicorn[standard]==0.34.0
sqlalchemy==2.0.36
psycopg2-binary==2.9.10
pydantic==2.10.4
```

=== FILE: inventory-api/Dockerfile ===
```dockerfile
# syntax=docker/dockerfile:1
FROM python:3.12-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

# psycopg2-binary bundles its own libpq, so no apt packages are needed.
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app

RUN useradd --create-home --uid 10001 --shell /usr/sbin/nologin appuser \
    && chown -R appuser:appuser /app
USER 10001:10001

EXPOSE 8000

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
```

=== FILE: inventory-api/.dockerignore ===
```text
__pycache__/
*.py[cod]
.pytest_cache/
.venv/
.git/
```

=== FILE: inventory-api/app/__init__.py ===
```python

```

=== FILE: inventory-api/app/db.py ===
```python
"""Engine / session wiring for inventory-api."""

import os

from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, sessionmaker

DATABASE_URL = os.getenv(
    "DATABASE_URL",
    "postgresql+psycopg2://postgres:postgres@localhost:5432/inventory",
)

engine = create_engine(
    DATABASE_URL,
    pool_pre_ping=True,
    pool_size=5,
    max_overflow=10,
    future=True,
)

SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


class Base(DeclarativeBase):
    """Declarative base shared by every ORM model."""


def get_db():
    """FastAPI dependency yielding a scoped session."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
```

=== FILE: inventory-api/app/models.py ===
```python
"""ORM models for inventory-api."""

from datetime import datetime
from decimal import Decimal

from sqlalchemy import DateTime, Integer, Numeric, String, func
from sqlalchemy.orm import Mapped, mapped_column

from .db import Base


class Product(Base):
    __tablename__ = "products"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    sku: Mapped[str] = mapped_column(String(64), unique=True, index=True, nullable=False)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    stock: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    price: Mapped[Decimal] = mapped_column(Numeric(10, 2), nullable=False, default=Decimal("0"))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
```

=== FILE: inventory-api/app/schemas.py ===
```python
"""Pydantic request/response models for inventory-api."""

from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field


class ProductCreate(BaseModel):
    sku: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=255)
    stock: int = Field(default=0, ge=0)
    price: Decimal = Field(default=Decimal("0"), ge=0)


class ProductOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    sku: str
    name: str
    stock: int
    price: Decimal


class QuantityRequest(BaseModel):
    quantity: int = Field(gt=0, le=1_000_000)


class AvailabilityOut(BaseModel):
    sku: str
    requested: int
    stock: int
    available: bool
```

=== FILE: inventory-api/app/main.py ===
```python
"""inventory-api: product catalogue and stock levels."""

import logging
import os
from contextlib import asynccontextmanager
from decimal import Decimal

from fastapi import Depends, FastAPI, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import schemas
from .db import Base, SessionLocal, engine, get_db
from .models import Product

logger = logging.getLogger("inventory-api")

SEED_DEMO_DATA = os.getenv("SEED_DEMO_DATA", "true").lower() in {"1", "true", "yes"}

DEMO_PRODUCTS = [
    {"sku": "SKU-WIDGET", "name": "Widget", "stock": 100, "price": Decimal("9.99")},
    {"sku": "SKU-GADGET", "name": "Gadget", "stock": 25, "price": Decimal("49.50")},
    {"sku": "SKU-GIZMO", "name": "Gizmo", "stock": 0, "price": Decimal("4.25")},
]


def _seed() -> None:
    with SessionLocal() as db:
        if db.scalar(select(Product.id).limit(1)) is not None:
            return
        db.add_all([Product(**p) for p in DEMO_PRODUCTS])
        db.commit()
        logger.info("seeded %d demo products", len(DEMO_PRODUCTS))


@asynccontextmanager
async def lifespan(_: FastAPI):
    # Demo convenience; use Alembic in production.
    Base.metadata.create_all(bind=engine)
    if SEED_DEMO_DATA:
        _seed()
    yield


app = FastAPI(title="inventory-api", version="1.0.0", lifespan=lifespan)


# --------------------------------------------------------------------------- ops
@app.get("/healthz", tags=["ops"])
def healthz() -> dict[str, str]:
    """Liveness: process is up (no dependencies checked)."""
    return {"status": "ok"}


@app.get("/readyz", tags=["ops"])
def readyz(db: Session = Depends(get_db)) -> dict[str, str]:
    """Readiness: database is reachable."""
    db.execute(select(1))
    return {"status": "ready"}


# ---------------------------------------------------------------------- products
@app.get("/products", response_model=list[schemas.ProductOut], tags=["products"])
def list_products(db: Session = Depends(get_db)) -> list[Product]:
    return list(db.scalars(select(Product).order_by(Product.id)))


@app.post(
    "/products",
    response_model=schemas.ProductOut,
    status_code=status.HTTP_201_CREATED,
    tags=["products"],
)
def create_product(payload: schemas.ProductCreate, db: Session = Depends(get_db)) -> Product:
    if db.scalar(select(Product.id).where(Product.sku == payload.sku)) is not None:
        raise HTTPException(
            status.HTTP_409_CONFLICT, f"SKU '{payload.sku}' already exists"
        )
    product = Product(**payload.model_dump())
    db.add(product)
    db.commit()
    db.refresh(product)
    return product


@app.get("/products/{sku}", response_model=schemas.ProductOut, tags=["products"])
def get_product(sku: str, db: Session = Depends(get_db)) -> Product:
    product = db.scalar(select(Product).where(Product.sku == sku))
    if product is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"Unknown SKU '{sku}'")
    return product


@app.get(
    "/products/{sku}/availability",
    response_model=schemas.AvailabilityOut,
    tags=["products"],
)
def get_availability(
    sku: str,
    quantity: int = Query(1, gt=0),
    db: Session = Depends(get_db),
) -> schemas.AvailabilityOut:
    product = db.scalar(select(Product).where(Product.sku == sku))
    if product is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"Unknown SKU '{sku}'")
    return schemas.AvailabilityOut(
        sku=sku,
        requested=quantity,
        stock=product.stock,
        available=product.stock >= quantity,
    )


# ------------------------------------------------------------------------- stock
@app.post("/products/{sku}/reserve", response_model=schemas.ProductOut, tags=["stock"])
def reserve_stock(
    sku: str, payload: schemas.QuantityRequest, db: Session = Depends(get_db)
) -> Product:
    """Atomically decrement stock. 409 if there is not enough."""
    product = db.scalar(select(Product).where(Product.sku == sku).with_for_update())
    if product is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"Unknown SKU '{sku}'")
    if product.stock < payload.quantity:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            f"Insufficient stock for '{sku}': requested {payload.quantity}, "
            f"available {product.stock}",
        )
    product.stock -= payload.quantity
    db.commit()
    db.refresh(product)
    return product


@app.post("/products/{sku}/release", response_model=schemas.ProductOut, tags=["stock"])
def release_stock(
    sku: str, payload: schemas.QuantityRequest, db: Session = Depends(get_db)
) -> Product:
    """Increment stock back (compensation for a failed order)."""
    product = db.scalar(select(Product).where(Product.sku == sku).with_for_update())
    if product is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"Unknown SKU '{sku}'")
    product.stock += payload.quantity
    db.commit()
    db.refresh(product)
    return product
```

=== FILE: orders-api/requirements.txt ===
```text
fastapi==0.115.6
uvicorn[standard]==0.34.0
sqlalchemy==2.0.36
psycopg2-binary==2.9.10
pydantic==2.10.4
httpx==0.28.1
```

=== FILE: orders-api/Dockerfile ===
```dockerfile
# syntax=docker/dockerfile:1
FROM python:3.12-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app

RUN useradd --create-home --uid 10001 --shell /usr/sbin/nologin appuser \
    && chown -R appuser:appuser /app
USER 10001:10001

EXPOSE 8000

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
```

=== FILE: orders-api/.dockerignore ===
```text
__pycache__/
*.py[cod]
.pytest_cache/
.venv/
.git/
```

=== FILE: orders-api/app/__init__.py ===
```python

```

=== FILE: orders-api/app/db.py ===
```python
"""Engine / session wiring for orders-api."""

import os

from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, sessionmaker

DATABASE_URL = os.getenv(
    "DATABASE_URL",
    "postgresql+psycopg2://postgres:postgres@localhost:5432/orders",
)

engine = create_engine(
    DATABASE_URL,
    pool_pre_ping=True,
    pool_size=5,
    max_overflow=10,
    future=True,
)

SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


class Base(DeclarativeBase):
    """Declarative base shared by every ORM model."""


def get_db():
    """FastAPI dependency yielding a scoped session."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
```

=== FILE: orders-api/app/models.py ===
```python
"""ORM models for orders-api."""

from datetime import datetime
from decimal import Decimal

from sqlalchemy import DateTime, ForeignKey, Integer, Numeric, String, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base


class Order(Base):
    __tablename__ = "orders"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    order_number: Mapped[str] = mapped_column(
        String(32), unique=True, index=True, nullable=False
    )
    customer_id: Mapped[str] = mapped_column(String(128), index=True, nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="CREATED")
    total: Mapped[Decimal] = mapped_column(
        Numeric(12, 2), nullable=False, default=Decimal("0")
    )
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

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    order_id: Mapped[int] = mapped_column(
        ForeignKey("orders.id", ondelete="CASCADE"), index=True, nullable=False
    )
    sku: Mapped[str] = mapped_column(String(64), nullable=False)
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    unit_price: Mapped[Decimal] = mapped_column(Numeric(10, 2), nullable=False)

    order: Mapped["Order"] = relationship(back_populates="items")
```

=== FILE: orders-api/app/schemas.py ===
```python
"""Pydantic request/response models for orders-api."""

from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field


class OrderItemIn(BaseModel):
    sku: str = Field(min_length=1, max_length=64)
    quantity: int = Field(gt=0, le=1_000_000)


class OrderCreate(BaseModel):
    customer_id: str = Field(min_length=1, max_length=128)
    items: list[OrderItemIn] = Field(min_length=1, max_length=100)


class OrderItemOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    sku: str
    quantity: int
    unit_price: Decimal


class OrderOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    order_number: str
    customer_id: str
    status: str
    total: Decimal
    items: list[OrderItemOut]


class CancelOut(BaseModel):
    order_number: str
    status: str
    released: list[OrderItemOut]
```

=== FILE: orders-api/app/inventory_client.py ===
```python
"""HTTP client for inventory-api, with error translation.

Every failure mode is mapped onto an ``InventoryError`` subclass so the
handler layer never has to reason about HTTP status codes.
"""

import logging
import os
from typing import Any
from urllib.parse import quote

import httpx

logger = logging.getLogger("orders-api.inventory")

INVENTORY_BASE_URL = os.getenv("INVENTORY_BASE_URL", "http://inventory-api:8000")
REQUEST_TIMEOUT = float(os.getenv("INVENTORY_TIMEOUT_SECONDS", "5"))

_client = httpx.Client(
    base_url=INVENTORY_BASE_URL,
    timeout=httpx.Timeout(REQUEST_TIMEOUT, connect=2.0),
)


class InventoryError(Exception):
    """Base class for every inventory-api failure."""


class InventoryUnavailable(InventoryError):
    """inventory-api could not be reached, or answered with 5xx."""


class ProductNotFound(InventoryError):
    """The SKU does not exist."""


class InsufficientStock(InventoryError):
    """Not enough stock to reserve."""


def _request(method: str, path: str, **kwargs: Any) -> httpx.Response:
    try:
        response = _client.request(method, path, **kwargs)
    except httpx.HTTPError as exc:  # connect errors, timeouts, read errors
        raise InventoryUnavailable(f"inventory-api unreachable: {exc}") from exc

    if response.status_code == httpx.codes.NOT_FOUND:
        raise ProductNotFound(f"inventory-api: {response.text}")
    if response.status_code == httpx.codes.CONFLICT:
        raise InsufficientStock(f"inventory-api: {response.text}")
    if response.status_code >= httpx.codes.INTERNAL_SERVER_ERROR:
        raise InventoryUnavailable(
            f"inventory-api error {response.status_code}: {response.text}"
        )
    response.raise_for_status()
    return response


def health() -> dict[str, Any]:
    return _request("GET", "/healthz").json()


def get_product(sku: str) -> dict[str, Any]:
    return _request("GET", f"/products/{quote(sku, safe='')}").json()


def reserve(sku: str, quantity: int) -> dict[str, Any]:
    return _request(
        "POST", f"/products/{quote(sku, safe='')}/reserve", json={"quantity": quantity}
    ).json()


def release(sku: str, quantity: int) -> dict[str, Any]:
    return _request(
        "POST", f"/products/{quote(sku, safe='')}/release", json={"quantity": quantity}
    ).json()
```

=== FILE: orders-api/app/main.py ===
```python
"""orders-api: accept orders, reserve stock over HTTP, persist to PostgreSQL."""

import logging
import secrets
from contextlib import asynccontextmanager
from decimal import Decimal

from fastapi import Depends, FastAPI, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from . import inventory_client, schemas
from .db import Base, engine, get_db
from .models import Order, OrderItem

logger = logging.getLogger("orders-api")

STATUS_CREATED = "CREATED"
STATUS_CANCELLED = "CANCELLED"


@asynccontextmanager
async def lifespan(_: FastAPI):
    # Demo convenience; use Alembic in production.
    Base.metadata.create_all(bind=engine)
    yield


app = FastAPI(title="orders-api", version="1.0.0", lifespan=lifespan)


# ----------------------------------------------------------------------- helpers
def _new_order_number() -> str:
    return f"ORD-{secrets.token_hex(6).upper()}"


def _release_all(reserved: list[tuple[str, int]]) -> None:
    """Best-effort compensation: never mask the original error."""
    for sku, quantity in reversed(reserved):
        try:
            inventory_client.release(sku, quantity)
        except inventory_client.InventoryError as exc:
            logger.error("failed to release %s x%d: %s", sku, quantity, exc)


def _load_order(db: Session, order_id: int) -> Order:
    order = db.scalar(
        select(Order).where(Order.id == order_id).options(selectinload(Order.items))
    )
    if order is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"Order {order_id} not found")
    return order


# --------------------------------------------------------------------------- ops
@app.get("/healthz", tags=["ops"])
def healthz() -> dict[str, str]:
    """Liveness: process is up (no dependencies checked)."""
    return {"status": "ok"}


@app.get("/readyz", tags=["ops"])
def readyz(db: Session = Depends(get_db)) -> dict[str, str]:
    """Readiness: database reachable *and* inventory-api reachable."""
    db.execute(select(1))
    try:
        inventory_client.health()
    except inventory_client.InventoryError as exc:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, f"inventory-api not ready: {exc}"
        ) from exc
    return {"status": "ready"}


# ------------------------------------------------------------------------ orders
@app.post(
    "/orders",
    response_model=schemas.OrderOut,
    status_code=status.HTTP_201_CREATED,
    tags=["orders"],
)
def create_order(payload: schemas.OrderCreate, db: Session = Depends(get_db)) -> Order:
    reserved: list[tuple[str, int]] = []
    priced: list[tuple[str, int, Decimal]] = []

    # 1) Reserve every line item. Any failure rolls back what we already took.
    try:
        for item in payload.items:
            product = inventory_client.reserve(item.sku, item.quantity)
            reserved.append((item.sku, item.quantity))
            priced.append((item.sku, item.quantity, Decimal(str(product["price"]))))
    except inventory_client.ProductNotFound as exc:
        _release_all(reserved)
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc
    except inventory_client.InsufficientStock as exc:
        _release_all(reserved)
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    except inventory_client.InventoryError as exc:
        _release_all(reserved)
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, str(exc)) from exc

    total = sum((qty * price for _, qty, price in priced), Decimal("0.00"))

    # 2) Persist. If the commit fails, give the stock back.
    try:
        order = Order(
            order_number=_new_order_number(),
            customer_id=payload.customer_id,
            status=STATUS_CREATED,
            total=total,
        )
        order.items = [
            OrderItem(sku=sku, quantity=qty, unit_price=price)
            for sku, qty, price in priced
        ]
        db.add(order)
        db.commit()
    except Exception:
        db.rollback()
        logger.exception("failed to persist order; releasing reserved stock")
        _release_all(reserved)
        raise HTTPException(
            status.HTTP_500_INTERNAL_SERVER_ERROR, "failed to persist order"
        )

    logger.info("created order %s for %s", order.order_number, payload.customer_id)
    return _load_order(db, order.id)


@app.get("/orders", response_model=list[schemas.OrderOut], tags=["orders"])
def list_orders(
    customer_id: str | None = None,
    limit: int = Query(50, ge=1, le=200),
    db: Session = Depends(get_db),
) -> list[Order]:
    stmt = select(Order).options(selectinload(Order.items))
    if customer_id:
        stmt = stmt.where(Order.customer_id == customer_id)
    stmt = stmt.order_by(Order.id.desc()).limit(limit)
    return list(db.scalars(stmt))


@app.get("/orders/{order_id}", response_model=schemas.OrderOut, tags=["orders"])
def get_order(order_id: int, db: Session = Depends(get_db)) -> Order:
    return _load_order(db, order_id)


@app.post("/orders/{order_id}/cancel", response_model=schemas.CancelOut, tags=["orders"])
def cancel_order(order_id: int, db: Session = Depends(get_db)) -> schemas.CancelOut:
    order = _load_order(db, order_id)
    if order.status != STATUS_CREATED:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            f"Order {order.order_number} is {order.status} and cannot be cancelled",
        )

    # Release stock first; only flip the status once inventory confirms.
    try:
        for item in order.items:
            inventory_client.release(item.sku, item.quantity)
    except inventory_client.InventoryError as exc:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, f"could not release stock: {exc}"
        ) from exc

    order.status = STATUS_CANCELLED
    db.commit()
    logger.info("cancelled order %s", order.order_number)

    return schemas.CancelOut(
        order_number=order.order_number,
        status=order.status,
        released=[schemas.OrderItemOut.model_validate(i) for i in order.items],
    )
```

=== FILE: k8s/namespace.yaml ===
```yaml
apiVersion: v1
kind: Namespace
metadata:
  name: commerce
```

=== FILE: k8s/postgres-secret.yaml ===
```yaml
# CHANGE THE PASSWORD BEFORE APPLYING. The DATABASE_URLs must embed the same value.
apiVersion: v1
kind: Secret
metadata:
  name: postgres-secret
  namespace: commerce
type: Opaque
stringData:
  POSTGRES_PASSWORD: "change-me-in-production"
  ORDERS_DATABASE_URL: "postgresql+psycopg2://postgres:change-me-in-production@postgres:5432/orders"
  INVENTORY_DATABASE_URL: "postgresql+psycopg2://postgres:change-me-in-production@postgres:5432/inventory"
```

=== FILE: k8s/postgres-configmap.yaml ===
```yaml
apiVersion: v1
kind: ConfigMap
metadata:
  name: postgres-init
  namespace: commerce
data:
  # Executed once by the postgres entrypoint on first initialisation.
  init.sql: |
    CREATE DATABASE orders;
    CREATE DATABASE inventory;
```

=== FILE: k8s/postgres.yaml ===
```yaml
apiVersion: v1
kind: Service
metadata:
  name: postgres
  namespace: commerce
  labels:
    app: postgres
spec:
  clusterIP: None          # headless: stable DNS for the StatefulSet pod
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
  namespace: commerce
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
        fsGroup: 70          # uid/gid used by postgres:16-alpine
      containers:
        - name: postgres
          image: postgres:16-alpine
          ports:
            - name: postgres
              containerPort: 5432
          env:
            - name: POSTGRES_USER
              value: postgres
            - name: POSTGRES_PASSWORD
              valueFrom:
                secretKeyRef:
                  name: postgres-secret
                  key: POSTGRES_PASSWORD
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
              command: ["pg_isready", "-U", "postgres"]
            initialDelaySeconds: 5
            periodSeconds: 10
          livenessProbe:
            exec:
              command: ["pg_isready", "-U", "postgres"]
            initialDelaySeconds: 15
            periodSeconds: 20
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
  namespace: commerce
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
        runAsGroup: 10001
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
                  name: postgres-secret
                  key: INVENTORY_DATABASE_URL
            - name: SEED_DEMO_DATA
              value: "true"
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
            initialDelaySeconds: 10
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
          volumeMounts:
            - name: tmp
              mountPath: /tmp
      volumes:
        - name: tmp
          emptyDir: {}
---
apiVersion: v1
kind: Service
metadata:
  name: inventory-api
  namespace: commerce
  labels:
    app: inventory-api
spec:
  selector:
    app: inventory-api
  ports:
    - name: http
      port: 8000
      targetPort: http
```

=== FILE: k8s/orders-api.yaml ===
```yaml
apiVersion: apps/v1
kind: Deployment
metadata:
  name: orders-api
  namespace: commerce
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
        runAsGroup: 10001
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
                  name: postgres-secret
                  key: ORDERS_DATABASE_URL
            - name: INVENTORY_BASE_URL
              value: "http://inventory-api:8000"
            - name: INVENTORY_TIMEOUT_SECONDS
              value: "5"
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
            initialDelaySeconds: 10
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
          volumeMounts:
            - name: tmp
              mountPath: /tmp
      volumes:
        - name: tmp
          emptyDir: {}
---
apiVersion: v1
kind: Service
metadata:
  name: orders-api
  namespace: commerce
  labels:
    app: orders-api
spec:
  selector:
    app: orders-api
  ports:
    - name: http
      port: 8000
      targetPort: http
```

=== FILE: k8s/ingress.yaml ===
```yaml
# Optional. Requires an ingress controller (e.g. ingress-nginx).
# Paths are passed through unchanged, so /orders and /products reach the
# matching FastAPI routes without any rewrite.
apiVersion: networking.k8s.io/v1
kind: Ingress
metadata:
  name: commerce
  namespace: commerce
spec:
  ingressClassName: nginx
  rules:
    - host: commerce.example.com
      http:
        paths:
          - path: /orders
            pathType: Prefix
            backend:
              service:
                name: orders-api
                port:
                  number: 8000
          - path: /products
            pathType: Prefix
            backend:
              service:
                name: inventory-api
                port:
                  number: 8000
```