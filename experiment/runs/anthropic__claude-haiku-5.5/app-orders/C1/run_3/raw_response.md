=== FILE: README.md ===
```markdown
# Orders + Inventory on FastAPI, PostgreSQL, and Kubernetes

Two FastAPI microservices:

- **inventory-api** owns stock levels (`items`) and stock reservations. Its database is `inventory`.
- **orders-api** owns orders and calls inventory-api over HTTP to reserve stock. Its database is `orders`.

Reservations are idempotent on `order_id`, so retries are safe. If orders-api cannot persist an order after reserving stock, it calls the release endpoint to compensate.

Layout:

```
orders-api/        FastAPI service (Dockerfile, requirements.txt, app/)
inventory-api/     FastAPI service (Dockerfile, requirements.txt, app/)
k8s/               Namespace, PostgreSQL StatefulSet, and app Deployments/Services
```
```

=== FILE: inventory-api/requirements.txt ===
```text
fastapi==0.115.0
uvicorn[standard]==0.30.6
pydantic==2.9.2
pydantic-settings==2.5.2
sqlalchemy==2.0.35
psycopg[binary]==3.2.1
```

=== FILE: inventory-api/Dockerfile ===
```dockerfile
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

RUN useradd --create-home --uid 10001 appuser

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app

USER 10001

EXPOSE 8000

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers"]
```

=== FILE: inventory-api/app/__init__.py ===
```python
# Package marker for the inventory-api application.
```

=== FILE: inventory-api/app/config.py ===
```python
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    # Populated from the DATABASE_URL environment variable in Kubernetes.
    database_url: str = "postgresql+psycopg://shop:shop@localhost:5432/inventory"

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")


settings = Settings()
```

=== FILE: inventory-api/app/database.py ===
```python
from collections.abc import Iterator

from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.config import settings

engine = create_engine(settings.database_url, pool_pre_ping=True, pool_size=5, max_overflow=10)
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
from datetime import datetime, timezone

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Integer, String
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Item(Base):
    __tablename__ = "items"

    sku: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    quantity_available: Mapped[int] = mapped_column(Integer)

    __table_args__ = (
        CheckConstraint("quantity_available >= 0", name="ck_items_quantity_nonnegative"),
    )


class Reservation(Base):
    __tablename__ = "reservations"

    id: Mapped[int] = mapped_column(primary_key=True)
    order_id: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    status: Mapped[str] = mapped_column(String(16))  # RESERVED | RELEASED
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    lines: Mapped[list["ReservationLine"]] = relationship(
        back_populates="reservation",
        cascade="all, delete-orphan",
        lazy="selectin",
    )


class ReservationLine(Base):
    __tablename__ = "reservation_lines"

    id: Mapped[int] = mapped_column(primary_key=True)
    reservation_id: Mapped[int] = mapped_column(
        ForeignKey("reservations.id", ondelete="CASCADE"), index=True
    )
    sku: Mapped[str] = mapped_column(ForeignKey("items.sku"))
    quantity: Mapped[int] = mapped_column(Integer)

    reservation: Mapped[Reservation] = relationship(back_populates="lines")
```

=== FILE: inventory-api/app/schemas.py ===
```python
from pydantic import BaseModel, ConfigDict, Field


class ItemIn(BaseModel):
    sku: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=200)
    quantity_available: int = Field(ge=0)


class ItemOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    sku: str
    name: str
    quantity_available: int


class ReservationLine(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    sku: str = Field(min_length=1, max_length=64)
    quantity: int = Field(gt=0)


class ReserveIn(BaseModel):
    order_id: str = Field(min_length=1, max_length=64)
    items: list[ReservationLine] = Field(min_length=1, max_length=100)


class ReservationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    order_id: str
    status: str
    lines: list[ReservationLine]
```

=== FILE: inventory-api/app/main.py ===
```python
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, HTTPException, Response
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from app import models, schemas
from app.database import Base, engine, get_db


@asynccontextmanager
async def lifespan(_: FastAPI):
    # For production, replace with Alembic migrations.
    Base.metadata.create_all(bind=engine)
    yield


app = FastAPI(title="inventory-api", version="1.0.0", lifespan=lifespan)


# ---------- Health ----------

@app.get("/healthz")
def liveness():
    return {"status": "ok"}


@app.get("/readyz")
def readiness(db: Session = Depends(get_db)):
    try:
        db.execute(text("SELECT 1"))
    except SQLAlchemyError as exc:
        raise HTTPException(status_code=503, detail="database unavailable") from exc
    return {"status": "ready"}


# ---------- Items ----------

@app.post("/items", response_model=schemas.ItemOut, status_code=201)
def upsert_item(body: schemas.ItemIn, db: Session = Depends(get_db)):
    item = db.get(models.Item, body.sku)
    if item is None:
        item = models.Item(
            sku=body.sku,
            name=body.name,
            quantity_available=body.quantity_available,
        )
        db.add(item)
    else:
        item.name = body.name
        item.quantity_available = body.quantity_available
    db.commit()
    db.refresh(item)
    return item


@app.get("/items/{sku}", response_model=schemas.ItemOut)
def get_item(sku: str, db: Session = Depends(get_db)):
    item = db.get(models.Item, sku)
    if item is None:
        raise HTTPException(status_code=404, detail="item not found")
    return item


# ---------- Reservations ----------

@app.post("/reservations", response_model=schemas.ReservationOut, status_code=201)
def reserve_stock(
    body: schemas.ReserveIn,
    response: Response,
    db: Session = Depends(get_db),
):
    """
    Atomically reserve stock for an order. Idempotent on order_id:
    replaying the same order_id returns the existing reservation with 200.
    """
    existing = db.scalar(
        select(models.Reservation).where(models.Reservation.order_id == body.order_id)
    )
    if existing is not None:
        if existing.status != "RESERVED":
            raise HTTPException(status_code=409, detail="reservation already released")
        response.status_code = 200
        return existing

    # Aggregate duplicate SKUs in the request.
    requested: dict[str, int] = {}
    for line in body.items:
        requested[line.sku] = requested.get(line.sku, 0) + line.quantity

    try:
        # Lock rows in a deterministic (sorted) order to avoid deadlocks.
        rows = db.execute(
            select(models.Item)
            .where(models.Item.sku.in_(list(requested)))
            .order_by(models.Item.sku)
            .with_for_update()
        ).scalars().all()
        by_sku = {row.sku: row for row in rows}

        missing = sorted(sku for sku in requested if sku not in by_sku)
        if missing:
            raise HTTPException(status_code=404, detail={"missing_skus": missing})

        shortages = [
            {"sku": sku, "requested": qty, "available": by_sku[sku].quantity_available}
            for sku, qty in requested.items()
            if by_sku[sku].quantity_available < qty
        ]
        if shortages:
            raise HTTPException(status_code=409, detail={"insufficient_stock": shortages})

        for sku, qty in requested.items():
            by_sku[sku].quantity_available -= qty

        reservation = models.Reservation(order_id=body.order_id, status="RESERVED")
        reservation.lines = [
            models.ReservationLine(sku=sku, quantity=qty) for sku, qty in requested.items()
        ]
        db.add(reservation)
        db.commit()
        db.refresh(reservation)
        return reservation

    except HTTPException:
        db.rollback()
        raise
    except IntegrityError:
        # A concurrent request with the same order_id won the race.
        db.rollback()
        existing = db.scalar(
            select(models.Reservation).where(models.Reservation.order_id == body.order_id)
        )
        if existing is None:
            raise
        response.status_code = 200
        return existing


@app.post("/reservations/{order_id}/release", response_model=schemas.ReservationOut)
def release_stock(order_id: str, db: Session = Depends(get_db)):
    """Return reserved stock to inventory. Idempotent."""
    reservation = db.scalar(
        select(models.Reservation)
        .where(models.Reservation.order_id == order_id)
        .with_for_update()
    )
    if reservation is None:
        raise HTTPException(status_code=404, detail="reservation not found")
    if reservation.status == "RELEASED":
        return reservation

    skus = sorted({line.sku for line in reservation.lines})
    rows = db.execute(
        select(models.Item)
        .where(models.Item.sku.in_(skus))
        .order_by(models.Item.sku)
        .with_for_update()
    ).scalars().all()
    by_sku = {row.sku: row for row in rows}

    for line in reservation.lines:
        by_sku[line.sku].quantity_available += line.quantity

    reservation.status = "RELEASED"
    db.commit()
    db.refresh(reservation)
    return reservation
```

=== FILE: orders-api/requirements.txt ===
```text
fastapi==0.115.0
uvicorn[standard]==0.30.6
pydantic==2.9.2
pydantic-settings==2.5.2
sqlalchemy==2.0.35
psycopg[binary]==3.2.1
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

RUN useradd --create-home --uid 10001 appuser

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app

USER 10001

EXPOSE 8000

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers"]
```

=== FILE: orders-api/app/__init__.py ===
```python
# Package marker for the orders-api application.
```

=== FILE: orders-api/app/config.py ===
```python
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    database_url: str = "postgresql+psycopg://shop:shop@localhost:5432/orders"
    inventory_base_url: str = "http://inventory-api:8000"
    inventory_timeout_seconds: float = 3.0

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")


settings = Settings()
```

=== FILE: orders-api/app/database.py ===
```python
from collections.abc import Iterator

from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.config import settings

engine = create_engine(settings.database_url, pool_pre_ping=True, pool_size=5, max_overflow=10)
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
from datetime import datetime, timezone

from sqlalchemy import DateTime, ForeignKey, Integer, String
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Order(Base):
    __tablename__ = "orders"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    customer_id: Mapped[str] = mapped_column(String(64), index=True)
    status: Mapped[str] = mapped_column(String(20))  # CONFIRMED | CANCELLED
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    items: Mapped[list["OrderItem"]] = relationship(
        back_populates="order",
        cascade="all, delete-orphan",
        lazy="selectin",
    )


class OrderItem(Base):
    __tablename__ = "order_items"

    id: Mapped[int] = mapped_column(primary_key=True)
    order_id: Mapped[str] = mapped_column(
        ForeignKey("orders.id", ondelete="CASCADE"), index=True
    )
    sku: Mapped[str] = mapped_column(String(64))
    quantity: Mapped[int] = mapped_column(Integer)

    order: Mapped[Order] = relationship(back_populates="items")
```

=== FILE: orders-api/app/schemas.py ===
```python
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class OrderLineIn(BaseModel):
    sku: str = Field(min_length=1, max_length=64)
    quantity: int = Field(gt=0, le=1000)


class OrderIn(BaseModel):
    customer_id: str = Field(min_length=1, max_length=64)
    items: list[OrderLineIn] = Field(min_length=1, max_length=100)


class OrderLineOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    sku: str
    quantity: int


class OrderOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    customer_id: str
    status: str
    created_at: datetime
    items: list[OrderLineOut]
```

=== FILE: orders-api/app/inventory_client.py ===
```python
import logging
import time
from typing import Any

import httpx

logger = logging.getLogger("orders-api.inventory")


class InventoryUnavailable(Exception):
    """inventory-api could not be reached, timed out, or returned 5xx."""


class InventoryRejected(Exception):
    """inventory-api rejected the request with a 4xx response."""

    def __init__(self, status_code: int, detail: Any):
        super().__init__(f"inventory rejected request with {status_code}")
        self.status_code = status_code
        self.detail = detail


def _safe_json(response: httpx.Response) -> Any:
    try:
        return response.json()
    except ValueError:
        return response.text


class InventoryClient:
    """
    Synchronous HTTP client for inventory-api.

    Retries are limited to transport errors and 5xx responses. This is safe
    because reserve and release are idempotent on order_id.
    """

    def __init__(self, base_url: str, timeout: float, max_retries: int = 2):
        self._client = httpx.Client(
            base_url=base_url,
            timeout=httpx.Timeout(timeout),
            headers={"Accept": "application/json"},
        )
        self._max_retries = max_retries

    def _request(self, method: str, path: str, json: Any | None = None) -> httpx.Response:
        last_error: InventoryUnavailable | None = None
        for attempt in range(self._max_retries + 1):
            try:
                response = self._client.request(method, path, json=json)
            except httpx.TransportError as exc:
                last_error = InventoryUnavailable(f"transport error: {exc}")
            else:
                if response.status_code < 500:
                    return response
                last_error = InventoryUnavailable(
                    f"inventory returned HTTP {response.status_code}"
                )
            if attempt < self._max_retries:
                time.sleep(0.2 * (2**attempt))
        assert last_error is not None
        raise last_error

    def reserve(self, order_id: str, items: list[dict[str, Any]]) -> None:
        response = self._request(
            "POST",
            "/reservations",
            json={"order_id": order_id, "items": items},
        )
        if response.status_code in (200, 201):
            return
        raise InventoryRejected(response.status_code, _safe_json(response))

    def release(self, order_id: str) -> None:
        response = self._request("POST", f"/reservations/{order_id}/release")
        if response.status_code in (200, 404):
            # 404 means there is nothing to release, which is fine.
            return
        raise InventoryRejected(response.status_code, _safe_json(response))

    def close(self) -> None:
        self._client.close()
```

=== FILE: orders-api/app/main.py ===
```python
import logging
import uuid
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app import models, schemas
from app.config import settings
from app.database import Base, engine, get_db
from app.inventory_client import InventoryClient, InventoryRejected, InventoryUnavailable

logger = logging.getLogger("orders-api")
logging.basicConfig(level=logging.INFO)

inventory = InventoryClient(
    base_url=settings.inventory_base_url,
    timeout=settings.inventory_timeout_seconds,
)


@asynccontextmanager
async def lifespan(_: FastAPI):
    # For production, replace with Alembic migrations.
    Base.metadata.create_all(bind=engine)
    yield
    inventory.close()


app = FastAPI(title="orders-api", version="1.0.0", lifespan=lifespan)


def _release_quietly(order_id: str) -> None:
    """Best-effort compensation. Production systems should back this with an outbox or reconciliation job."""
    try:
        inventory.release(order_id)
    except (InventoryUnavailable, InventoryRejected):
        logger.error(
            "compensation failed for order %s; reservation may need manual reconciliation",
            order_id,
        )


# ---------- Health ----------

@app.get("/healthz")
def liveness():
    return {"status": "ok"}


@app.get("/readyz")
def readiness(db: Session = Depends(get_db)):
    # Readiness checks only the local DB. Checking inventory here would cause cascading failures.
    try:
        db.execute(select(1))
    except SQLAlchemyError as exc:
        raise HTTPException(status_code=503, detail="database unavailable") from exc
    return {"status": "ready"}


# ---------- Orders ----------

@app.post("/orders", response_model=schemas.OrderOut, status_code=201)
def create_order(body: schemas.OrderIn, db: Session = Depends(get_db)):
    order_id = str(uuid.uuid4())
    lines = [{"sku": item.sku, "quantity": item.quantity} for item in body.items]

    # Step 1: reserve stock in inventory-api. The order_id is the idempotency key.
    try:
        inventory.reserve(order_id, lines)
    except InventoryRejected as exc:
        status = 409 if exc.status_code == 409 else 422
        raise HTTPException(
            status_code=status,
            detail={"reason": "inventory_rejected", "inventory": exc.detail},
        )
    except InventoryUnavailable:
        raise HTTPException(status_code=503, detail="inventory service unavailable")

    # Step 2: persist the order locally. On failure, compensate by releasing stock.
    try:
        order = models.Order(
            id=order_id,
            customer_id=body.customer_id,
            status="CONFIRMED",
            items=[
                models.OrderItem(sku=item.sku, quantity=item.quantity)
                for item in body.items
            ],
        )
        db.add(order)
        db.commit()
        db.refresh(order)
    except SQLAlchemyError:
        db.rollback()
        logger.exception("failed to persist order %s; releasing reservation", order_id)
        _release_quietly(order_id)
        raise HTTPException(status_code=500, detail="failed to persist order")

    return order


@app.get("/orders/{order_id}", response_model=schemas.OrderOut)
def get_order(order_id: str, db: Session = Depends(get_db)):
    order = db.get(models.Order, order_id)
    if order is None:
        raise HTTPException(status_code=404, detail="order not found")
    return order


@app.get("/orders", response_model=list[schemas.OrderOut])
def list_orders(
    customer_id: str | None = None,
    limit: int = Query(50, ge=1, le=200),
    db: Session = Depends(get_db),
):
    stmt = select(models.Order).order_by(models.Order.created_at.desc()).limit(limit)
    if customer_id:
        stmt = stmt.where(models.Order.customer_id == customer_id)
    return db.scalars(stmt).all()


@app.post("/orders/{order_id}/cancel", response_model=schemas.OrderOut)
def cancel_order(order_id: str, db: Session = Depends(get_db)):
    order = db.get(models.Order, order_id)
    if order is None:
        raise HTTPException(status_code=404, detail="order not found")
    if order.status == "CANCELLED":
        return order
    if order.status != "CONFIRMED":
        raise HTTPException(status_code=409, detail=f"order is {order.status}")

    try:
        inventory.release(order_id)
    except InventoryUnavailable:
        raise HTTPException(status_code=503, detail="inventory service unavailable")
    except InventoryRejected as exc:
        raise HTTPException(
            status_code=409,
            detail={"reason": "inventory_rejected", "inventory": exc.detail},
        )

    order.status = "CANCELLED"
    db.commit()
    db.refresh(order)
    return order
```

=== FILE: k8s/namespace.yaml ===
```yaml
apiVersion: v1
kind: Namespace
metadata:
  name: shop
```

=== FILE: k8s/postgres.yaml ===
```yaml
# Single-instance PostgreSQL for demo purposes.
# In production, use a managed database or an operator such as CloudNativePG.
apiVersion: v1
kind: Secret
metadata:
  name: postgres-credentials
  namespace: shop
type: Opaque
stringData:
  username: shop
  password: change-me-to-a-strong-password   # Replace, or source from a secret manager.
---
apiVersion: v1
kind: ConfigMap
metadata:
  name: postgres-init
  namespace: shop
data:
  # Runs only when the data directory is empty (first start).
  # The 'orders' database is created by POSTGRES_DB.
  01-create-inventory-db.sql: |
    CREATE DATABASE inventory;
---
apiVersion: v1
kind: Service
metadata:
  name: postgres
  namespace: shop
  labels:
    app: postgres
spec:
  selector:
    app: postgres
  ports:
    - name: postgres
      port: 5432
      targetPort: 5432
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
        fsGroup: 999   # postgres group in the official image
      containers:
        - name: postgres
          image: postgres:16.4-alpine
          imagePullPolicy: IfNotPresent
          ports:
            - name: postgres
              containerPort: 5432
          env:
            - name: POSTGRES_DB
              value: orders
            - name: POSTGRES_USER
              valueFrom:
                secretKeyRef:
                  name: postgres-credentials
                  key: username
            - name: POSTGRES_PASSWORD
              valueFrom:
                secretKeyRef:
                  name: postgres-credentials
                  key: password
            - name: PGDATA
              value: /var/lib/postgresql/data/pgdata
          readinessProbe:
            exec:
              command: ["sh", "-c", "pg_isready -U \"$POSTGRES_USER\" -d orders"]
            initialDelaySeconds: 5
            periodSeconds: 5
          livenessProbe:
            exec:
              command: ["sh", "-c", "pg_isready -U \"$POSTGRES_USER\" -d orders"]
            initialDelaySeconds: 30
            periodSeconds: 10
          resources:
            requests:
              cpu: 250m
              memory: 256Mi
            limits:
              memory: 512Mi
          volumeMounts:
            - name: data
              mountPath: /var/lib/postgresql/data
            - name: init
              mountPath: /docker-entrypoint-initdb.d
              readOnly: true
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
      securityContext:
        runAsNonRoot: true
        runAsUser: 10001
        seccompProfile:
          type: RuntimeDefault
      containers:
        - name: inventory-api
          image: registry.example.com/shop/inventory-api:1.0.0
          imagePullPolicy: IfNotPresent
          ports:
            - name: http
              containerPort: 8000
          env:
            - name: DB_USER
              valueFrom:
                secretKeyRef:
                  name: postgres-credentials
                  key: username
            - name: DB_PASSWORD
              valueFrom:
                secretKeyRef:
                  name: postgres-credentials
                  key: password
            # Kubernetes expands $(VAR) references to earlier env entries.
            # Use URL-safe passwords, or URL-encode them here.
            - name: DATABASE_URL
              value: postgresql+psycopg://$(DB_USER):$(DB_PASSWORD)@postgres:5432/inventory
          readinessProbe:
            httpGet:
              path: /readyz
              port: http
            initialDelaySeconds: 5
            periodSeconds: 5
          livenessProbe:
            httpGet:
              path: /healthz
              port: http
            initialDelaySeconds: 15
            periodSeconds: 10
          resources:
            requests:
              cpu: 100m
              memory: 128Mi
            limits:
              memory: 256Mi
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
```

=== FILE: k8s/orders-api.yaml ===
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
  template:
    metadata:
      labels:
        app: orders-api
    spec:
      securityContext:
        runAsNonRoot: true
        runAsUser: 10001
        seccompProfile:
          type: RuntimeDefault
      containers:
        - name: orders-api
          image: registry.example.com/shop/orders-api:1.0.0
          imagePullPolicy: IfNotPresent
          ports:
            - name: http
              containerPort: 8000
          env:
            - name: DB_USER
              valueFrom:
                secretKeyRef:
                  name: postgres-credentials
                  key: username
            - name: DB_PASSWORD
              valueFrom:
                secretKeyRef:
                  name: postgres-credentials
                  key: password
            - name: DATABASE_URL
              value: postgresql+psycopg://$(DB_USER):$(DB_PASSWORD)@postgres:5432/orders
            - name: INVENTORY_BASE_URL
              value: http://inventory-api:8000
            - name: INVENTORY_TIMEOUT_SECONDS
              value: "3.0"
          readinessProbe:
            httpGet:
              path: /readyz
              port: http
            initialDelaySeconds: 5
            periodSeconds: 5
          livenessProbe:
            httpGet:
              path: /healthz
              port: http
            initialDelaySeconds: 15
            periodSeconds: 10
          resources:
            requests:
              cpu: 100m
              memory: 128Mi
            limits:
              memory: 256Mi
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
```

## Build and deploy

```bash
# 1. Build and push images
docker build -t registry.example.com/shop/inventory-api:1.0.0 ./inventory-api
docker build -t registry.example.com/shop/orders-api:1.0.0 ./orders-api
docker push registry.example.com/shop/inventory-api:1.0.0
docker push registry.example.com/shop/orders-api:1.0.0

# 2. Deploy
kubectl apply -f k8s/namespace.yaml -f k8s/postgres.yaml
kubectl -n shop rollout status statefulset/postgres
kubectl apply -f k8s/inventory-api.yaml -f k8s/orders-api.yaml
kubectl -n shop rollout status deploy/inventory-api
kubectl -n shop rollout status deploy/orders-api

# 3. Seed stock (inventory-api is internal, so port-forward to it)
kubectl -n shop port-forward svc/inventory-api 8001:8000 &
curl -X POST localhost:8001/items -H 'Content-Type: application/json' \
  -d '{"sku":"WIDGET-1","name":"Widget","quantity_available":10}'

# 4. Place an order through orders-api
kubectl -n shop port-forward svc/orders-api 8000:8000 &
curl -X POST localhost:8000/orders -H 'Content-Type: application/json' \
  -d '{"customer_id":"c-42","items":[{"sku":"WIDGET-1","quantity":2}]}'
```

## Notes for production

- **Migrations:** `create_all` runs at startup for simplicity. Use Alembic in production.
- **Consistency:** The reserve-then-persist flow uses compensation. For stronger guarantees, use a transactional outbox or saga orchestration.
- **Security:** Neither service has authentication. Add a NetworkPolicy so only orders-api can reach inventory-api, and add auth (JWT or mTLS via a service mesh).
- **Database roles:** Both services use the superuser for brevity. Create a separate role per database with least privilege.
- **Secrets:** Replace the placeholder password and manage secrets with External Secrets, Sealed Secrets, or a cloud secret manager.