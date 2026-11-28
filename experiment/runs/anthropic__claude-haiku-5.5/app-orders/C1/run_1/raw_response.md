=== FILE: inventory-api/requirements.txt ===
```text
fastapi==0.115.2
uvicorn[standard]==0.31.1
SQLAlchemy==2.0.36
psycopg[binary]==3.2.3
pydantic==2.9.2
pydantic-settings==2.6.1
```

=== FILE: inventory-api/Dockerfile ===
```dockerfile
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

RUN useradd --uid 10001 --create-home appuser

COPY requirements.txt .
RUN pip install -r requirements.txt

COPY app ./app

USER 10001
EXPOSE 8000

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
```

=== FILE: inventory-api/app/__init__.py ===
```python
# package marker
```

=== FILE: inventory-api/app/config.py ===
```python
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=None, extra="ignore")

    database_url: str = "postgresql+psycopg://app:app@localhost:5432/inventory"
    seed_demo_data: bool = True


settings = Settings()
```

=== FILE: inventory-api/app/db.py ===
```python
from collections.abc import Iterator

from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from .config import settings

engine = create_engine(settings.database_url, pool_pre_ping=True, pool_size=5, max_overflow=5)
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
from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, Integer, JSON, String, func
from sqlalchemy.orm import Mapped, mapped_column

from .db import Base


class InventoryItem(Base):
    __tablename__ = "inventory_items"
    __table_args__ = (
        CheckConstraint("quantity_available >= 0", name="ck_quantity_non_negative"),
    )

    sku: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    unit_price_cents: Mapped[int] = mapped_column(Integer)
    quantity_available: Mapped[int] = mapped_column(Integer)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class Reservation(Base):
    __tablename__ = "reservations"

    order_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    status: Mapped[str] = mapped_column(String(16))  # RESERVED | RELEASED
    lines: Mapped[list[dict]] = mapped_column(JSON)  # [{sku, quantity, unit_price_cents}]
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
```

=== FILE: inventory-api/app/schemas.py ===
```python
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class ItemUpsert(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    unit_price_cents: int = Field(ge=0)
    quantity_available: int = Field(ge=0)


class ItemOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    sku: str
    name: str
    unit_price_cents: int
    quantity_available: int
    updated_at: datetime


class ReservationLineIn(BaseModel):
    sku: str = Field(min_length=1, max_length=64)
    quantity: int = Field(gt=0, le=1000)


class ReservationIn(BaseModel):
    order_id: str = Field(min_length=1, max_length=64)
    items: list[ReservationLineIn] = Field(min_length=1, max_length=100)


class ReservationLineOut(BaseModel):
    sku: str
    quantity: int
    unit_price_cents: int


class ReservationOut(BaseModel):
    order_id: str
    status: str
    lines: list[ReservationLineOut]
```

=== FILE: inventory-api/app/main.py ===
```python
import logging
import time
from collections import Counter
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, HTTPException, Response
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session

from .config import settings
from .db import Base, SessionLocal, engine, get_db
from .models import InventoryItem, Reservation
from .schemas import ItemOut, ItemUpsert, ReservationIn, ReservationLineOut, ReservationOut

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("inventory-api")

RESERVED = "RESERVED"
RELEASED = "RELEASED"

SEED_ITEMS = [
    {"sku": "WIDGET-001", "name": "Blue Widget", "unit_price_cents": 1999, "quantity_available": 100},
    {"sku": "GADGET-002", "name": "Deluxe Gadget", "unit_price_cents": 4999, "quantity_available": 25},
    {"sku": "GIZMO-003", "name": "Mini Gizmo", "unit_price_cents": 750, "quantity_available": 500},
]


def init_db(retries: int = 30, delay_seconds: float = 2.0) -> None:
    """Create tables, retrying while PostgreSQL is still starting up."""
    for attempt in range(1, retries + 1):
        try:
            Base.metadata.create_all(bind=engine)
            return
        except OperationalError as exc:
            log.warning("database not ready (attempt %d/%d): %s", attempt, retries, exc.orig)
            time.sleep(delay_seconds)
    raise RuntimeError("database unavailable after retries")


def seed_demo_data() -> None:
    with SessionLocal() as db:
        for row in SEED_ITEMS:
            if db.get(InventoryItem, row["sku"]) is None:
                db.add(InventoryItem(**row))
        db.commit()


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    if settings.seed_demo_data:
        seed_demo_data()
    yield


app = FastAPI(title="inventory-api", version="1.0.0", lifespan=lifespan)


def _reservation_out(order_id: str, status: str, lines: list[dict]) -> ReservationOut:
    return ReservationOut(
        order_id=order_id,
        status=status,
        lines=[ReservationLineOut(**line) for line in lines],
    )


def _existing_reservation_response(existing: Reservation, response: Response) -> ReservationOut:
    """Idempotent replay: same order_id returns the existing reservation."""
    if existing.status != RESERVED:
        raise HTTPException(status_code=409, detail="Reservation for this order was already released")
    response.status_code = 200
    return _reservation_out(existing.order_id, existing.status, existing.lines)


@app.get("/healthz")
def healthz():
    return {"status": "ok"}


@app.get("/readyz")
def readyz(db: Session = Depends(get_db)):
    db.execute(text("SELECT 1"))
    return {"status": "ready"}


@app.get("/items", response_model=list[ItemOut])
def list_items(db: Session = Depends(get_db)):
    return db.scalars(select(InventoryItem).order_by(InventoryItem.sku)).all()


@app.get("/items/{sku}", response_model=ItemOut)
def get_item(sku: str, db: Session = Depends(get_db)):
    item = db.get(InventoryItem, sku)
    if item is None:
        raise HTTPException(status_code=404, detail=f"Unknown SKU: {sku}")
    return item


@app.put("/items/{sku}", response_model=ItemOut)
def upsert_item(sku: str, body: ItemUpsert, db: Session = Depends(get_db)):
    item = db.get(InventoryItem, sku)
    if item is None:
        item = InventoryItem(sku=sku, **body.model_dump())
        db.add(item)
    else:
        for field, value in body.model_dump().items():
            setattr(item, field, value)
    db.commit()
    db.refresh(item)
    return item


@app.post(
    "/reservations",
    response_model=ReservationOut,
    status_code=201,
    responses={200: {"description": "Reservation already existed (idempotent replay)"},
               404: {"description": "Unknown SKU"},
               409: {"description": "Insufficient stock"}},
)
def create_reservation(body: ReservationIn, response: Response, db: Session = Depends(get_db)):
    existing = db.get(Reservation, body.order_id)
    if existing is not None:
        return _existing_reservation_response(existing, response)

    # Aggregate duplicate SKUs and lock rows in sorted order to avoid deadlocks.
    requested: Counter[str] = Counter()
    for line in body.items:
        requested[line.sku] += line.quantity

    try:
        items: dict[str, InventoryItem] = {}
        for sku in sorted(requested):
            item = db.execute(
                select(InventoryItem).where(InventoryItem.sku == sku).with_for_update()
            ).scalar_one_or_none()
            if item is None:
                raise HTTPException(status_code=404, detail=f"Unknown SKU: {sku}")
            if item.quantity_available < requested[sku]:
                raise HTTPException(
                    status_code=409,
                    detail=(
                        f"Insufficient stock for {sku}: requested {requested[sku]}, "
                        f"available {item.quantity_available}"
                    ),
                )
            items[sku] = item

        lines = []
        for sku, qty in sorted(requested.items()):
            items[sku].quantity_available -= qty
            lines.append({"sku": sku, "quantity": qty, "unit_price_cents": items[sku].unit_price_cents})

        db.add(Reservation(order_id=body.order_id, status=RESERVED, lines=lines))
        db.commit()
    except HTTPException:
        db.rollback()
        raise
    except IntegrityError:
        # Another request inserted the same order_id concurrently.
        db.rollback()
        raced = db.get(Reservation, body.order_id)
        if raced is None:
            raise HTTPException(status_code=409, detail="Concurrent reservation conflict, retry")
        return _existing_reservation_response(raced, response)

    response.status_code = 201
    return _reservation_out(body.order_id, RESERVED, lines)


@app.post("/reservations/{order_id}/release", response_model=ReservationOut)
def release_reservation(order_id: str, db: Session = Depends(get_db)):
    try:
        reservation = db.execute(
            select(Reservation).where(Reservation.order_id == order_id).with_for_update()
        ).scalar_one_or_none()
        if reservation is None:
            raise HTTPException(status_code=404, detail="Reservation not found")
        if reservation.status == RELEASED:
            return _reservation_out(order_id, reservation.status, reservation.lines)

        for line in sorted(reservation.lines, key=lambda l: l["sku"]):
            item = db.execute(
                select(InventoryItem).where(InventoryItem.sku == line["sku"]).with_for_update()
            ).scalar_one()
            item.quantity_available += line["quantity"]

        reservation.status = RELEASED
        db.commit()
    except HTTPException:
        db.rollback()
        raise

    return _reservation_out(order_id, RELEASED, reservation.lines)
```

=== FILE: orders-api/requirements.txt ===
```text
fastapi==0.115.2
uvicorn[standard]==0.31.1
SQLAlchemy==2.0.36
psycopg[binary]==3.2.3
pydantic==2.9.2
pydantic-settings==2.6.1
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

RUN useradd --uid 10001 --create-home appuser

COPY requirements.txt .
RUN pip install -r requirements.txt

COPY app ./app

USER 10001
EXPOSE 8000

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
```

=== FILE: orders-api/app/__init__.py ===
```python
# package marker
```

=== FILE: orders-api/app/config.py ===
```python
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=None, extra="ignore")

    database_url: str = "postgresql+psycopg://app:app@localhost:5432/orders"
    inventory_base_url: str = "http://localhost:8001"
    inventory_timeout_seconds: float = 3.0


settings = Settings()
```

=== FILE: orders-api/app/db.py ===
```python
from collections.abc import Iterator

from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from .config import settings

engine = create_engine(settings.database_url, pool_pre_ping=True, pool_size=5, max_overflow=5)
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
import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Integer, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base


class Order(Base):
    __tablename__ = "orders"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    customer_id: Mapped[str] = mapped_column(String(64), index=True)
    status: Mapped[str] = mapped_column(String(16), index=True)
    total_cents: Mapped[int] = mapped_column(Integer, default=0)
    failure_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    items: Mapped[list["OrderItem"]] = relationship(
        back_populates="order",
        cascade="all, delete-orphan",
        lazy="selectin",
        order_by="OrderItem.id",
    )


class OrderItem(Base):
    __tablename__ = "order_items"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    order_id: Mapped[str] = mapped_column(
        ForeignKey("orders.id", ondelete="CASCADE"), index=True
    )
    sku: Mapped[str] = mapped_column(String(64))
    quantity: Mapped[int] = mapped_column(Integer)
    unit_price_cents: Mapped[int] = mapped_column(Integer, default=0)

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
    unit_price_cents: int


class OrderOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    customer_id: str
    status: str
    total_cents: int
    failure_reason: str | None
    created_at: datetime
    items: list[OrderLineOut]
```

=== FILE: orders-api/app/inventory_client.py ===
```python
import httpx


class InventoryError(Exception):
    """Base class for inventory call failures."""


class InventoryUnavailable(InventoryError):
    """Network failure, timeout, or unexpected 5xx from inventory-api."""


class InsufficientStock(InventoryError):
    """Inventory rejected the reservation with 409."""

    def __init__(self, detail: str):
        super().__init__(detail)
        self.detail = detail


class InventoryRejected(InventoryError):
    """Inventory rejected the request as invalid (404 unknown SKU, 422 validation)."""

    def __init__(self, detail: str):
        super().__init__(detail)
        self.detail = detail


def _detail(resp: httpx.Response) -> str:
    try:
        return str(resp.json().get("detail", resp.text))
    except ValueError:
        return resp.text


class InventoryClient:
    """
    Synchronous HTTP client for inventory-api.

    - Connection-level failures are retried by the transport (safe: nothing was sent).
    - Reservations are idempotent on order_id, so the caller may safely retry
      a reserve call after an ambiguous failure.
    """

    def __init__(self, base_url: str, timeout_seconds: float):
        self._client = httpx.Client(
            base_url=base_url.rstrip("/"),
            timeout=httpx.Timeout(timeout_seconds),
            transport=httpx.HTTPTransport(retries=2),
        )

    def reserve(self, order_id: str, items: list[dict]) -> dict:
        try:
            resp = self._client.post(
                "/reservations", json={"order_id": order_id, "items": items}
            )
        except httpx.HTTPError as exc:
            raise InventoryUnavailable(f"inventory-api request failed: {exc}") from exc

        if resp.status_code in (200, 201):
            return resp.json()
        if resp.status_code == 409:
            raise InsufficientStock(_detail(resp))
        if resp.status_code in (404, 422):
            raise InventoryRejected(_detail(resp))
        raise InventoryUnavailable(f"inventory-api returned HTTP {resp.status_code}")

    def release(self, order_id: str) -> None:
        try:
            resp = self._client.post(f"/reservations/{order_id}/release")
        except httpx.HTTPError as exc:
            raise InventoryUnavailable(f"inventory-api request failed: {exc}") from exc

        if resp.status_code == 200:
            return
        if resp.status_code == 404:
            # Nothing was ever reserved for this order; nothing to release.
            return
        raise InventoryUnavailable(f"inventory-api returned HTTP {resp.status_code} on release")

    def close(self) -> None:
        self._client.close()
```

=== FILE: orders-api/app/main.py ===
```python
import logging
import time
from collections import Counter
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, HTTPException, Request
from sqlalchemy import text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from .config import settings
from .db import Base, engine, get_db
from .inventory_client import (
    InsufficientStock,
    InventoryClient,
    InventoryRejected,
    InventoryUnavailable,
)
from .models import Order, OrderItem
from .schemas import OrderIn, OrderOut

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("orders-api")

PENDING = "PENDING"
CONFIRMED = "CONFIRMED"
REJECTED = "REJECTED"
FAILED = "FAILED"
CANCELLED = "CANCELLED"


def init_db(retries: int = 30, delay_seconds: float = 2.0) -> None:
    for attempt in range(1, retries + 1):
        try:
            Base.metadata.create_all(bind=engine)
            return
        except OperationalError as exc:
            log.warning("database not ready (attempt %d/%d): %s", attempt, retries, exc.orig)
            time.sleep(delay_seconds)
    raise RuntimeError("database unavailable after retries")


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    client = InventoryClient(settings.inventory_base_url, settings.inventory_timeout_seconds)
    app.state.inventory = client
    try:
        yield
    finally:
        client.close()


app = FastAPI(title="orders-api", version="1.0.0", lifespan=lifespan)


def get_inventory(request: Request) -> InventoryClient:
    return request.app.state.inventory


def _load_order(db: Session, order_id: str) -> Order:
    order = db.get(Order, order_id)
    if order is None:
        raise HTTPException(status_code=404, detail="Order not found")
    return order


@app.get("/healthz")
def healthz():
    return {"status": "ok"}


@app.get("/readyz")
def readyz(db: Session = Depends(get_db)):
    db.execute(text("SELECT 1"))
    return {"status": "ready"}


@app.post(
    "/orders",
    response_model=OrderOut,
    status_code=201,
    responses={
        409: {"description": "Insufficient stock; order persisted as REJECTED"},
        422: {"description": "Unknown SKU; order persisted as REJECTED"},
        503: {"description": "inventory-api unavailable; order persisted as FAILED"},
    },
)
def create_order(
    body: OrderIn,
    db: Session = Depends(get_db),
    inventory: InventoryClient = Depends(get_inventory),
):
    # Merge duplicate SKUs so inventory and the order agree on quantities.
    quantities: Counter[str] = Counter()
    for line in body.items:
        quantities[line.sku] += line.quantity

    order = Order(customer_id=body.customer_id, status=PENDING, total_cents=0)
    order.items = [
        OrderItem(sku=sku, quantity=qty, unit_price_cents=0)
        for sku, qty in sorted(quantities.items())
    ]
    db.add(order)
    db.commit()  # persist the PENDING order before calling downstream
    order_id = order.id

    try:
        reservation = inventory.reserve(
            order_id,
            [{"sku": sku, "quantity": qty} for sku, qty in sorted(quantities.items())],
        )
    except InsufficientStock as exc:
        order.status = REJECTED
        order.failure_reason = exc.detail
        db.commit()
        raise HTTPException(
            status_code=409,
            detail={"order_id": order_id, "status": REJECTED, "reason": exc.detail},
        )
    except InventoryRejected as exc:
        order.status = REJECTED
        order.failure_reason = exc.detail
        db.commit()
        raise HTTPException(
            status_code=422,
            detail={"order_id": order_id, "status": REJECTED, "reason": exc.detail},
        )
    except InventoryUnavailable as exc:
        order.status = FAILED
        order.failure_reason = str(exc)
        db.commit()
        log.error("order %s failed: %s", order_id, exc)
        raise HTTPException(
            status_code=503,
            detail={
                "order_id": order_id,
                "status": FAILED,
                "reason": "inventory service unavailable; retry or cancel",
            },
        )

    prices = {line["sku"]: int(line["unit_price_cents"]) for line in reservation["lines"]}
    for item in order.items:
        item.unit_price_cents = prices[item.sku]
    order.total_cents = sum(i.unit_price_cents * i.quantity for i in order.items)
    order.status = CONFIRMED
    db.commit()
    db.refresh(order)
    return order


@app.get("/orders/{order_id}", response_model=OrderOut)
def get_order(order_id: str, db: Session = Depends(get_db)):
    return _load_order(db, order_id)


@app.post("/orders/{order_id}/cancel", response_model=OrderOut)
def cancel_order(
    order_id: str,
    db: Session = Depends(get_db),
    inventory: InventoryClient = Depends(get_inventory),
):
    order = _load_order(db, order_id)
    if order.status == CANCELLED:
        return order
    if order.status not in (CONFIRMED, FAILED):
        raise HTTPException(
            status_code=409,
            detail=f"Order in status {order.status} cannot be cancelled",
        )

    try:
        inventory.release(order.id)
    except InventoryUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc))

    order.status = CANCELLED
    db.commit()
    return order
```

=== FILE: k8s/00-namespace.yaml ===
```yaml
apiVersion: v1
kind: Namespace
metadata:
  name: orders-system
```

=== FILE: k8s/01-postgres.yaml ===
```yaml
apiVersion: v1
kind: Secret
metadata:
  name: postgres-credentials
  namespace: orders-system
type: Opaque
stringData:
  POSTGRES_USER: app
  POSTGRES_PASSWORD: change-me-please   # use a real secret manager in production
---
apiVersion: v1
kind: ConfigMap
metadata:
  name: postgres-init
  namespace: orders-system
data:
  init-databases.sql: |
    CREATE DATABASE orders OWNER app;
    CREATE DATABASE inventory OWNER app;
---
# Headless service required by the StatefulSet for stable network identity.
apiVersion: v1
kind: Service
metadata:
  name: postgres-hl
  namespace: orders-system
  labels:
    app: postgres
spec:
  clusterIP: None
  selector:
    app: postgres
  ports:
    - name: postgres
      port: 5432
      targetPort: 5432
---
apiVersion: v1
kind: Service
metadata:
  name: postgres
  namespace: orders-system
  labels:
    app: postgres
spec:
  type: ClusterIP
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
  labels:
    app: postgres
spec:
  serviceName: postgres-hl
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
          imagePullPolicy: IfNotPresent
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
          readinessProbe:
            exec:
              command: ["sh", "-c", "pg_isready -U \"$POSTGRES_USER\" -d postgres"]
            initialDelaySeconds: 5
            periodSeconds: 10
          livenessProbe:
            exec:
              command: ["sh", "-c", "pg_isready -U \"$POSTGRES_USER\" -d postgres"]
            initialDelaySeconds: 30
            periodSeconds: 20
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

=== FILE: k8s/02-inventory-api.yaml ===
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
  strategy:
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
      containers:
        - name: inventory-api
          image: inventory-api:latest
          imagePullPolicy: IfNotPresent
          ports:
            - name: http
              containerPort: 8000
          env:
            - name: DB_PASSWORD
              valueFrom:
                secretKeyRef:
                  name: postgres-credentials
                  key: POSTGRES_PASSWORD
            - name: DATABASE_URL
              value: "postgresql+psycopg://app:$(DB_PASSWORD)@postgres:5432/inventory"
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
            initialDelaySeconds: 15
            periodSeconds: 20
          resources:
            requests:
              cpu: 100m
              memory: 128Mi
            limits:
              memory: 256Mi
          securityContext:
            allowPrivilegeEscalation: false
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

=== FILE: k8s/03-orders-api.yaml ===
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
  strategy:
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
      containers:
        - name: orders-api
          image: orders-api:latest
          imagePullPolicy: IfNotPresent
          ports:
            - name: http
              containerPort: 8000
          env:
            - name: DB_PASSWORD
              valueFrom:
                secretKeyRef:
                  name: postgres-credentials
                  key: POSTGRES_PASSWORD
            - name: DATABASE_URL
              value: "postgresql+psycopg://app:$(DB_PASSWORD)@postgres:5432/orders"
            - name: INVENTORY_BASE_URL
              value: "http://inventory-api:8000"
            - name: INVENTORY_TIMEOUT_SECONDS
              value: "3"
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
              memory: 256Mi
          securityContext:
            allowPrivilegeEscalation: false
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

---

## Build and run

```bash
# Build images
docker build -t inventory-api:latest ./inventory-api
docker build -t orders-api:latest ./orders-api

# For kind/minikube, load local images into the cluster
kind load docker-image inventory-api:latest orders-api:latest

# Deploy
kubectl apply -f k8s/00-namespace.yaml
kubectl apply -f k8s/01-postgres.yaml
kubectl apply -f k8s/02-inventory-api.yaml
kubectl apply -f k8s/03-orders-api.yaml

# Exercise the system
kubectl -n orders-system port-forward svc/orders-api 8000:8000 &

curl -s -X POST localhost:8000/orders \
  -H 'content-type: application/json' \
  -d '{"customer_id":"cust-1","items":[{"sku":"WIDGET-001","quantity":2},{"sku":"GIZMO-003","quantity":5}]}'

curl -s localhost:8000/orders/<order_id>
curl -s -X POST localhost:8000/orders/<order_id>/cancel
```

Notes on the design:

- **Consistency:** orders-api persists the order as `PENDING` before calling inventory, then moves it to `CONFIRMED`, `REJECTED`, or `FAILED`. Inventory reservations are atomic (`SELECT ... FOR UPDATE` in one transaction) and idempotent on `order_id`, so retries are safe.
- **Known limitation:** if inventory reserves stock but orders-api crashes before committing `CONFIRMED`, the order stays `PENDING`/`FAILED` while stock is held. Cancelling releases it. For production, consider a transactional outbox or a reconciliation job, and replace `create_all` with Alembic migrations.
- **Demo data:** inventory seeds three SKUs at startup (`SEED_DEMO_DATA=true`). Set it to `"false"` in production and manage stock via `PUT /items/{sku}`.