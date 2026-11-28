This is a complete two-service system with PostgreSQL. `orders-api` reserves stock in `inventory-api` over HTTP before confirming an order. Reservations are idempotent, and failed orders release their stock.

**Design notes**
- **Order saga:** The order is persisted as `PENDING`, then stock is reserved with `reservation_id = order_id`. On success it becomes `CONFIRMED`. On insufficient stock it becomes `REJECTED` (409). On timeout or 5xx it is released and marked `FAILED` (503).
- **Idempotency:** `POST /reservations` and `DELETE /reservations/{id}` are safe to retry, so compensation is safe even when the original request's outcome is unknown.
- **Concurrency:** Stock rows are locked with `SELECT ... FOR UPDATE` in sorted SKU order, and a CHECK constraint prevents negative stock.
- **Databases:** One PostgreSQL instance hosts two databases, `orders` and `inventory`, one per service.

=== FILE: orders-api/app/__init__.py ===
```python
```

=== FILE: orders-api/app/config.py ===
```python
import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Settings:
    database_url: str = os.getenv(
        "DATABASE_URL",
        "postgresql+psycopg://app:app@localhost:5432/orders",
    )
    inventory_base_url: str = os.getenv("INVENTORY_BASE_URL", "http://localhost:8001")
    inventory_timeout_seconds: float = float(os.getenv("INVENTORY_TIMEOUT_SECONDS", "3"))


settings = Settings()
```

=== FILE: orders-api/app/database.py ===
```python
import logging
import time

from sqlalchemy import create_engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import DeclarativeBase, sessionmaker

from .config import settings

log = logging.getLogger("orders-api.db")

engine = create_engine(settings.database_url, pool_pre_ping=True)
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


class Base(DeclarativeBase):
    pass


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def init_db(base, retries: int = 10, delay_seconds: float = 2.0) -> None:
    """Create tables, retrying while PostgreSQL is still starting up.
    Use Alembic migrations in production instead of create_all."""
    for attempt in range(1, retries + 1):
        try:
            base.metadata.create_all(bind=engine)
            return
        except SQLAlchemyError as exc:
            if attempt == retries:
                raise
            log.warning("database not ready (attempt %d/%d): %s", attempt, retries, exc)
            time.sleep(delay_seconds)
```

=== FILE: orders-api/app/models.py ===
```python
import uuid
from datetime import datetime, timezone

from sqlalchemy import DateTime, ForeignKey, Integer, String
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .database import Base

STATUS_PENDING = "PENDING"
STATUS_CONFIRMED = "CONFIRMED"
STATUS_REJECTED = "REJECTED"
STATUS_FAILED = "FAILED"


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Order(Base):
    __tablename__ = "orders"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    customer_id: Mapped[str] = mapped_column(String(64), index=True)
    status: Mapped[str] = mapped_column(String(20), default=STATUS_PENDING, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    items: Mapped[list["OrderItem"]] = relationship(
        back_populates="order",
        cascade="all, delete-orphan",
        lazy="selectin",
    )


class OrderItem(Base):
    __tablename__ = "order_items"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    order_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("orders.id", ondelete="CASCADE"), index=True
    )
    sku: Mapped[str] = mapped_column(String(64))
    quantity: Mapped[int] = mapped_column(Integer)

    order: Mapped[Order] = relationship(back_populates="items")
```

=== FILE: orders-api/app/schemas.py ===
```python
import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class OrderItemIn(BaseModel):
    sku: str = Field(min_length=1, max_length=64)
    quantity: int = Field(gt=0, le=10_000)


class OrderCreate(BaseModel):
    customer_id: str = Field(min_length=1, max_length=64)
    items: list[OrderItemIn] = Field(min_length=1, max_length=100)


class OrderItemOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    sku: str
    quantity: int


class OrderOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    customer_id: str
    status: str
    created_at: datetime
    items: list[OrderItemOut]
```

=== FILE: orders-api/app/inventory_client.py ===
```python
import logging
import uuid
from typing import Any

import httpx

log = logging.getLogger("orders-api.inventory")


class InventoryUnavailable(Exception):
    """Inventory could not be reached, timed out, or returned a 5xx."""


class InsufficientStock(Exception):
    def __init__(self, detail: Any):
        super().__init__("insufficient stock")
        self.detail = detail


class InventoryClient:
    def __init__(self, base_url: str, timeout: float):
        self._http = httpx.Client(base_url=base_url, timeout=timeout)

    def close(self) -> None:
        self._http.close()

    def reserve(self, reservation_id: uuid.UUID, lines: list[dict]) -> None:
        payload = {"reservation_id": str(reservation_id), "items": lines}
        try:
            resp = self._http.post("/reservations", json=payload)
        except httpx.RequestError as exc:
            raise InventoryUnavailable(f"reserve request failed: {exc}") from exc

        if resp.status_code == 409:
            raise InsufficientStock(resp.json().get("detail"))
        if resp.status_code >= 500:
            raise InventoryUnavailable(f"reserve returned {resp.status_code}")
        resp.raise_for_status()  # unexpected 4xx -> surfaces as a bug

    def release_quietly(self, reservation_id: uuid.UUID) -> None:
        """Best-effort compensation. Release is idempotent, so it is safe
        even if the original reservation never landed."""
        try:
            resp = self._http.delete(f"/reservations/{reservation_id}")
            resp.raise_for_status()
        except httpx.HTTPError as exc:
            log.error(
                "failed to release reservation %s; manual reconciliation required: %s",
                reservation_id,
                exc,
            )
```

=== FILE: orders-api/app/main.py ===
```python
import logging
import uuid
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, HTTPException, Query
from sqlalchemy import select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from . import models, schemas
from .config import settings
from .database import Base, get_db, init_db
from .inventory_client import InsufficientStock, InventoryClient, InventoryUnavailable

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("orders-api")

inventory = InventoryClient(settings.inventory_base_url, settings.inventory_timeout_seconds)


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db(Base)
    yield
    inventory.close()


app = FastAPI(title="orders-api", version="1.0.0", lifespan=lifespan)


def _set_status(db: Session, order: models.Order, status: str) -> None:
    order.status = status
    db.commit()
    db.refresh(order)


@app.get("/livez")
def livez():
    return {"status": "alive"}


@app.get("/health")
def health(db: Session = Depends(get_db)):
    db.execute(text("SELECT 1"))
    return {"status": "ok"}


@app.post(
    "/orders",
    response_model=schemas.OrderOut,
    status_code=201,
    responses={
        409: {"description": "Insufficient stock"},
        503: {"description": "Inventory service unavailable"},
    },
)
def create_order(payload: schemas.OrderCreate, db: Session = Depends(get_db)):
    # 1. Persist the order first so a crash leaves a visible PENDING record.
    order = models.Order(
        customer_id=payload.customer_id,
        status=models.STATUS_PENDING,
        items=[models.OrderItem(sku=i.sku, quantity=i.quantity) for i in payload.items],
    )
    db.add(order)
    db.commit()
    db.refresh(order)

    # 2. Reserve stock in inventory-api, using the order id as the reservation id.
    lines = [{"sku": i.sku, "quantity": i.quantity} for i in payload.items]
    try:
        inventory.reserve(order.id, lines)
    except InsufficientStock as exc:
        _set_status(db, order, models.STATUS_REJECTED)
        raise HTTPException(status_code=409, detail=exc.detail)
    except InventoryUnavailable as exc:
        log.warning("inventory unavailable for order %s: %s", order.id, exc)
        inventory.release_quietly(order.id)  # the reserve may have landed despite the error
        _set_status(db, order, models.STATUS_FAILED)
        raise HTTPException(status_code=503, detail="inventory service unavailable")

    # 3. Confirm. If this fails, undo the reservation.
    try:
        _set_status(db, order, models.STATUS_CONFIRMED)
    except SQLAlchemyError:
        db.rollback()
        log.exception("failed to confirm order %s; releasing stock", order.id)
        inventory.release_quietly(order.id)
        raise HTTPException(status_code=500, detail="failed to confirm order")

    return order


@app.get("/orders/{order_id}", response_model=schemas.OrderOut)
def get_order(order_id: uuid.UUID, db: Session = Depends(get_db)):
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
```

=== FILE: orders-api/requirements.txt ===
```text
fastapi==0.115.2
uvicorn==0.31.0
SQLAlchemy==2.0.36
psycopg[binary]==3.2.3
pydantic==2.9.2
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

RUN groupadd --system --gid 10001 app \
 && useradd --system --uid 10001 --gid app --no-create-home app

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
import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Settings:
    database_url: str = os.getenv(
        "DATABASE_URL",
        "postgresql+psycopg://app:app@localhost:5432/inventory",
    )


settings = Settings()
```

=== FILE: inventory-api/app/database.py ===
```python
import logging
import time

from sqlalchemy import create_engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import DeclarativeBase, sessionmaker

from .config import settings

log = logging.getLogger("inventory-api.db")

engine = create_engine(settings.database_url, pool_pre_ping=True)
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


class Base(DeclarativeBase):
    pass


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def init_db(base, retries: int = 10, delay_seconds: float = 2.0) -> None:
    """Create tables, retrying while PostgreSQL is still starting up.
    Use Alembic migrations in production instead of create_all."""
    for attempt in range(1, retries + 1):
        try:
            base.metadata.create_all(bind=engine)
            return
        except SQLAlchemyError as exc:
            if attempt == retries:
                raise
            log.warning("database not ready (attempt %d/%d): %s", attempt, retries, exc)
            time.sleep(delay_seconds)
```

=== FILE: inventory-api/app/models.py ===
```python
import uuid
from datetime import datetime, timezone

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Integer, String
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .database import Base


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class StockItem(Base):
    __tablename__ = "stock_items"
    __table_args__ = (
        CheckConstraint("quantity_available >= 0", name="ck_stock_items_non_negative"),
    )

    sku: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    quantity_available: Mapped[int] = mapped_column(Integer)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )


class Reservation(Base):
    __tablename__ = "reservations"

    reservation_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    status: Mapped[str] = mapped_column(String(20), default="ACTIVE", index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    lines: Mapped[list["ReservationLine"]] = relationship(
        back_populates="reservation",
        cascade="all, delete-orphan",
        lazy="selectin",
    )


class ReservationLine(Base):
    __tablename__ = "reservation_lines"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    reservation_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("reservations.reservation_id", ondelete="CASCADE"), index=True
    )
    sku: Mapped[str] = mapped_column(String(64))
    quantity: Mapped[int] = mapped_column(Integer)

    reservation: Mapped[Reservation] = relationship(back_populates="lines")
```

=== FILE: inventory-api/app/schemas.py ===
```python
import uuid

from pydantic import BaseModel, ConfigDict, Field


class StockItemUpsert(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    quantity_available: int = Field(ge=0)


class StockItemOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    sku: str
    name: str
    quantity_available: int


class LineItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    sku: str = Field(min_length=1, max_length=64)
    quantity: int = Field(gt=0, le=10_000)


class ReservationIn(BaseModel):
    reservation_id: uuid.UUID
    items: list[LineItem] = Field(min_length=1, max_length=100)


class ReservationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    reservation_id: uuid.UUID
    status: str
    lines: list[LineItem]
```

=== FILE: inventory-api/app/main.py ===
```python
import logging
import uuid
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, HTTPException, Query, Response, status
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from . import models, schemas
from .database import Base, get_db, init_db

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("inventory-api")


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db(Base)
    yield


app = FastAPI(title="inventory-api", version="1.0.0", lifespan=lifespan)


def _aggregate(items: list[schemas.LineItem]) -> dict[str, int]:
    totals: dict[str, int] = {}
    for item in items:
        totals[item.sku] = totals.get(item.sku, 0) + item.quantity
    return totals


def _lock_stock(db: Session, skus) -> dict[str, models.StockItem]:
    """Lock stock rows in a consistent (sorted) order to avoid deadlocks."""
    rows = db.scalars(
        select(models.StockItem)
        .where(models.StockItem.sku.in_(list(skus)))
        .order_by(models.StockItem.sku)
        .with_for_update()
    ).all()
    return {row.sku: row for row in rows}


@app.get("/livez")
def livez():
    return {"status": "alive"}


@app.get("/health")
def health(db: Session = Depends(get_db)):
    db.execute(text("SELECT 1"))
    return {"status": "ok"}


# ---- Stock administration -------------------------------------------------

@app.put("/items/{sku}", response_model=schemas.StockItemOut)
def upsert_item(sku: str, body: schemas.StockItemUpsert, db: Session = Depends(get_db)):
    item = db.get(models.StockItem, sku)
    if item is None:
        item = models.StockItem(sku=sku, name=body.name, quantity_available=body.quantity_available)
        db.add(item)
    else:
        item.name = body.name
        item.quantity_available = body.quantity_available
    db.commit()
    db.refresh(item)
    return item


@app.get("/items/{sku}", response_model=schemas.StockItemOut)
def get_item(sku: str, db: Session = Depends(get_db)):
    item = db.get(models.StockItem, sku)
    if item is None:
        raise HTTPException(status_code=404, detail="item not found")
    return item


@app.get("/items", response_model=list[schemas.StockItemOut])
def list_items(limit: int = Query(100, ge=1, le=500), db: Session = Depends(get_db)):
    return db.scalars(select(models.StockItem).order_by(models.StockItem.sku).limit(limit)).all()


# ---- Reservations ---------------------------------------------------------

@app.post(
    "/reservations",
    response_model=schemas.ReservationOut,
    status_code=201,
    responses={
        200: {"description": "Reservation already exists (idempotent replay)"},
        409: {"description": "Insufficient stock"},
    },
)
def create_reservation(
    body: schemas.ReservationIn,
    response: Response,
    db: Session = Depends(get_db),
):
    existing = db.get(models.Reservation, body.reservation_id)
    if existing is not None:
        if existing.status == "RELEASED":
            raise HTTPException(status_code=409, detail="reservation already released")
        response.status_code = status.HTTP_200_OK
        return existing

    quantities = _aggregate(body.items)

    try:
        stock = _lock_stock(db, quantities.keys())

        shortages = []
        for sku, qty in sorted(quantities.items()):
            available = stock[sku].quantity_available if sku in stock else 0
            if available < qty:
                shortages.append({"sku": sku, "requested": qty, "available": available})

        if shortages:
            db.rollback()
            raise HTTPException(
                status_code=409,
                detail={"message": "insufficient stock", "shortages": shortages},
            )

        for sku, qty in quantities.items():
            stock[sku].quantity_available -= qty

        reservation = models.Reservation(
            reservation_id=body.reservation_id,
            status="ACTIVE",
            lines=[models.ReservationLine(sku=s, quantity=q) for s, q in quantities.items()],
        )
        db.add(reservation)
        db.commit()
    except IntegrityError:
        # A concurrent request with the same reservation_id won the race.
        db.rollback()
        existing = db.get(models.Reservation, body.reservation_id)
        if existing is None:
            raise
        response.status_code = status.HTTP_200_OK
        return existing

    db.refresh(reservation)
    return reservation


@app.get("/reservations/{reservation_id}", response_model=schemas.ReservationOut)
def get_reservation(reservation_id: uuid.UUID, db: Session = Depends(get_db)):
    reservation = db.get(models.Reservation, reservation_id)
    if reservation is None:
        raise HTTPException(status_code=404, detail="reservation not found")
    return reservation


@app.delete("/reservations/{reservation_id}", status_code=204)
def release_reservation(reservation_id: uuid.UUID, db: Session = Depends(get_db)):
    """Idempotent: releasing a missing or already-released reservation is a no-op."""
    reservation = db.get(models.Reservation, reservation_id, with_for_update=True)
    if reservation is None or reservation.status == "RELEASED":
        db.rollback()
        return Response(status_code=status.HTTP_204_NO_CONTENT)

    quantities = _aggregate(
        [schemas.LineItem(sku=line.sku, quantity=line.quantity) for line in reservation.lines]
    )
    stock = _lock_stock(db, quantities.keys())
    for sku, qty in quantities.items():
        stock[sku].quantity_available += qty

    reservation.status = "RELEASED"
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
```

=== FILE: inventory-api/requirements.txt ===
```text
fastapi==0.115.2
uvicorn==0.31.0
SQLAlchemy==2.0.36
psycopg[binary]==3.2.3
pydantic==2.9.2
```

=== FILE: inventory-api/Dockerfile ===
```dockerfile
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

RUN groupadd --system --gid 10001 app \
 && useradd --system --uid 10001 --gid app --no-create-home app

COPY requirements.txt .
RUN pip install -r requirements.txt

COPY app ./app

USER 10001

EXPOSE 8000

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
```

=== FILE: k8s/00-namespace.yaml ===
```yaml
apiVersion: v1
kind: Namespace
metadata:
  name: orders-system
```

=== FILE: k8s/01-secrets.yaml ===
```yaml
# Placeholder credentials. Replace them, or source them from a secret manager
# (External Secrets, Sealed Secrets, Vault) before any real deployment.
apiVersion: v1
kind: Secret
metadata:
  name: postgres-credentials
  namespace: orders-system
type: Opaque
stringData:
  POSTGRES_USER: app
  POSTGRES_PASSWORD: change-me-please
---
apiVersion: v1
kind: Secret
metadata:
  name: orders-api-secret
  namespace: orders-system
type: Opaque
stringData:
  DATABASE_URL: postgresql+psycopg://app:change-me-please@postgres:5432/orders
---
apiVersion: v1
kind: Secret
metadata:
  name: inventory-api-secret
  namespace: orders-system
type: Opaque
stringData:
  DATABASE_URL: postgresql+psycopg://app:change-me-please@postgres:5432/inventory
```

=== FILE: k8s/02-postgres.yaml ===
```yaml
apiVersion: v1
kind: ConfigMap
metadata:
  name: postgres-init
  namespace: orders-system
data:
  # Runs only on first initialization of an empty data volume.
  # The "orders" database is created by POSTGRES_DB below.
  01-create-databases.sql: |
    CREATE DATABASE inventory;
---
apiVersion: v1
kind: Service
metadata:
  name: postgres
  namespace: orders-system
  labels:
    app: postgres
spec:
  clusterIP: None   # headless, required by the StatefulSet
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
  namespace: orders-system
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
      containers:
        - name: postgres
          image: postgres:16.4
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
                  key: POSTGRES_USER
            - name: POSTGRES_PASSWORD
              valueFrom:
                secretKeyRef:
                  name: postgres-credentials
                  key: POSTGRES_PASSWORD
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

=== FILE: k8s/03-inventory-api.yaml ===
```yaml
apiVersion: apps/v1
kind: Deployment
metadata:
  name: inventory-api
  namespace: orders-system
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
          image: inventory-api:1.0.0
          imagePullPolicy: IfNotPresent
          ports:
            - name: http
              containerPort: 8000
          env:
            - name: DATABASE_URL
              valueFrom:
                secretKeyRef:
                  name: inventory-api-secret
                  key: DATABASE_URL
          readinessProbe:
            httpGet:
              path: /health
              port: http
            initialDelaySeconds: 5
            periodSeconds: 10
          livenessProbe:
            httpGet:
              path: /livez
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
            allowPrivilegeEscalation: false
            readOnlyRootFilesystem: true
            capabilities:
              drop: ["ALL"]
---
apiVersion: v1
kind: Service
metadata:
  name: inventory-api
  namespace: orders-system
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

=== FILE: k8s/04-orders-api.yaml ===
```yaml
apiVersion: apps/v1
kind: Deployment
metadata:
  name: orders-api
  namespace: orders-system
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
          image: orders-api:1.0.0
          imagePullPolicy: IfNotPresent
          ports:
            - name: http
              containerPort: 8000
          env:
            - name: DATABASE_URL
              valueFrom:
                secretKeyRef:
                  name: orders-api-secret
                  key: DATABASE_URL
            - name: INVENTORY_BASE_URL
              value: http://inventory-api:8000
            - name: INVENTORY_TIMEOUT_SECONDS
              value: "3"
          readinessProbe:
            httpGet:
              path: /health
              port: http
            initialDelaySeconds: 5
            periodSeconds: 10
          livenessProbe:
            httpGet:
              path: /livez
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
            allowPrivilegeEscalation: false
            readOnlyRootFilesystem: true
            capabilities:
              drop: ["ALL"]
---
apiVersion: v1
kind: Service
metadata:
  name: orders-api
  namespace: orders-system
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

=== FILE: k8s/05-seed-inventory-job.yaml ===
```yaml
# Optional: seeds sample stock. Safe to re-run (PUT is an upsert).
apiVersion: batch/v1
kind: Job
metadata:
  name: seed-inventory
  namespace: orders-system
spec:
  backoffLimit: 5
  template:
    spec:
      restartPolicy: Never
      containers:
        - name: seed
          image: curlimages/curl:8.8.0
          command: ["sh", "-c"]
          args:
            - |
              set -e
              curl -fsS -X PUT http://inventory-api:8000/items/SKU-1001 \
                -H 'Content-Type: application/json' \
                -d '{"name":"Widget","quantity_available":100}'
              curl -fsS -X PUT http://inventory-api:8000/items/SKU-2002 \
                -H 'Content-Type: application/json' \
                -d '{"name":"Gadget","quantity_available":5}'
```

---

**Build and deploy**

```bash
docker build -t orders-api:1.0.0 ./orders-api
docker build -t inventory-api:1.0.0 ./inventory-api
# For kind/minikube: kind load docker-image orders-api:1.0.0 inventory-api:1.0.0
# For a remote cluster: tag and push to your registry, then update the image fields.

kubectl apply -f k8s/00-namespace.yaml
kubectl apply -f k8s/01-secrets.yaml
kubectl apply -f k8s/02-postgres.yaml
kubectl apply -f k8s/03-inventory-api.yaml
kubectl apply -f k8s/04-orders-api.yaml
kubectl apply -f k8s/05-seed-inventory-job.yaml
```

**Smoke test**

```bash
kubectl -n orders-system port-forward svc/orders-api 8000:8000 &

curl -s -X POST localhost:8000/orders \
  -H 'Content-Type: application/json' \
  -d '{"customer_id":"c-42","items":[{"sku":"SKU-1001","quantity":2}]}'

# Expect 409 with shortages for SKU-2002 when requesting more than 5 units:
curl -s -X POST localhost:8000/orders \
  -H 'Content-Type: application/json' \
  -d '{"customer_id":"c-42","items":[{"sku":"SKU-2002","quantity":50}]}'
```

**Known limitations for production**
- Replace `create_all` with Alembic migrations and use per-service database roles.
- Orders stuck in `PENDING` after a crash need a reconciler that queries inventory and releases or confirms them. A transactional outbox would be the next step.
- Add authentication, tracing (OpenTelemetry), and a circuit breaker around the inventory client.