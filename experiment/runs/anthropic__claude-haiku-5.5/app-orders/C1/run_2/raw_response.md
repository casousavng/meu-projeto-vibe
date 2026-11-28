=== FILE: inventory-api/requirements.txt ===
```text
fastapi==0.115.0
uvicorn[standard]==0.30.6
SQLAlchemy==2.0.35
psycopg[binary]==3.2.1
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

RUN useradd --create-home --uid 10001 appuser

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

=== FILE: inventory-api/app/database.py ===
```python
import os
from collections.abc import Iterator

from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

DATABASE_URL = os.environ["DATABASE_URL"]

engine = create_engine(DATABASE_URL, pool_pre_ping=True, pool_size=10, max_overflow=10)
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

from sqlalchemy import JSON, CheckConstraint, DateTime, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from .database import Base

RESERVED = "RESERVED"
RELEASED = "RELEASED"


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Product(Base):
    __tablename__ = "products"
    __table_args__ = (
        CheckConstraint("quantity >= 0", name="ck_products_quantity_nonnegative"),
    )

    sku: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    quantity: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )


class Reservation(Base):
    __tablename__ = "reservations"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    items: Mapped[list] = mapped_column(JSON, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
```

=== FILE: inventory-api/app/schemas.py ===
```python
from pydantic import BaseModel, ConfigDict, Field


class ProductUpsert(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    quantity: int = Field(ge=0)


class ProductOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    sku: str
    name: str
    quantity: int


class ReservationLine(BaseModel):
    sku: str = Field(min_length=1, max_length=64)
    quantity: int = Field(gt=0)


class ReservationRequest(BaseModel):
    reservation_id: str = Field(min_length=1, max_length=64)
    items: list[ReservationLine] = Field(min_length=1)


class ReservationOut(BaseModel):
    reservation_id: str
    status: str
    items: list[ReservationLine]
```

=== FILE: inventory-api/app/main.py ===
```python
import logging
from collections import defaultdict
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, HTTPException, Response, status
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .database import Base, engine, get_db
from .models import RELEASED, RESERVED, Product, Reservation
from .schemas import (
    ProductOut,
    ProductUpsert,
    ReservationLine,
    ReservationOut,
    ReservationRequest,
)

logger = logging.getLogger("inventory-api")


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Creates tables if missing. For production, prefer migrations (e.g. Alembic).
    Base.metadata.create_all(bind=engine)
    yield


app = FastAPI(title="inventory-api", version="1.0.0", lifespan=lifespan)


def _reservation_out(r: Reservation) -> ReservationOut:
    return ReservationOut(
        reservation_id=r.id,
        status=r.status,
        items=[ReservationLine(**item) for item in r.items],
    )


# ---------- health ----------

@app.get("/healthz")
def healthz() -> dict:
    return {"status": "ok"}


@app.get("/readyz")
def readyz(db: Session = Depends(get_db)) -> dict:
    try:
        db.execute(text("SELECT 1"))
    except Exception as exc:
        raise HTTPException(status_code=503, detail="database unavailable") from exc
    return {"status": "ready"}


# ---------- products ----------

@app.put("/products/{sku}", response_model=ProductOut)
def upsert_product(sku: str, body: ProductUpsert, db: Session = Depends(get_db)):
    product = db.get(Product, sku)
    if product is None:
        product = Product(sku=sku, name=body.name, quantity=body.quantity)
        db.add(product)
    else:
        product.name = body.name
        product.quantity = body.quantity
    db.commit()
    db.refresh(product)
    return product


@app.get("/products/{sku}", response_model=ProductOut)
def get_product(sku: str, db: Session = Depends(get_db)):
    product = db.get(Product, sku)
    if product is None:
        raise HTTPException(status_code=404, detail="product not found")
    return product


# ---------- reservations ----------

@app.post("/reservations", response_model=ReservationOut, status_code=201)
def create_reservation(
    body: ReservationRequest,
    response: Response,
    db: Session = Depends(get_db),
):
    """
    Atomically reserves stock for all lines or none.
    Idempotent: replaying the same reservation_id returns the stored result (200).
    """
    existing = db.get(Reservation, body.reservation_id)
    if existing is not None:
        response.status_code = status.HTTP_200_OK
        return _reservation_out(existing)

    wanted: dict[str, int] = defaultdict(int)
    for line in body.items:
        wanted[line.sku] += line.quantity

    try:
        # Lock rows in sorted SKU order to avoid deadlocks between concurrent requests.
        for sku in sorted(wanted):
            product = db.execute(
                select(Product).where(Product.sku == sku).with_for_update()
            ).scalar_one_or_none()
            if product is None:
                raise HTTPException(status_code=404, detail=f"unknown sku: {sku}")
            if product.quantity < wanted[sku]:
                raise HTTPException(
                    status_code=409,
                    detail={
                        "sku": sku,
                        "requested": wanted[sku],
                        "available": product.quantity,
                    },
                )
            product.quantity -= wanted[sku]

        reservation = Reservation(
            id=body.reservation_id,
            status=RESERVED,
            items=[line.model_dump() for line in body.items],
        )
        db.add(reservation)
        db.commit()
    except HTTPException:
        db.rollback()
        raise
    except IntegrityError:
        # Lost a race with an identical reservation_id; return the winner's result.
        db.rollback()
        existing = db.get(Reservation, body.reservation_id)
        if existing is None:
            raise
        response.status_code = status.HTTP_200_OK
        return _reservation_out(existing)

    return _reservation_out(reservation)


@app.post("/reservations/{reservation_id}/release", response_model=ReservationOut)
def release_reservation(reservation_id: str, db: Session = Depends(get_db)):
    """Returns reserved stock to inventory. Idempotent."""
    try:
        reservation = db.execute(
            select(Reservation).where(Reservation.id == reservation_id).with_for_update()
        ).scalar_one_or_none()
        if reservation is None:
            raise HTTPException(status_code=404, detail="reservation not found")

        if reservation.status == RELEASED:
            db.rollback()
            return _reservation_out(reservation)

        for line in sorted(reservation.items, key=lambda i: i["sku"]):
            product = db.execute(
                select(Product).where(Product.sku == line["sku"]).with_for_update()
            ).scalar_one()
            product.quantity += line["quantity"]

        reservation.status = RELEASED
        db.commit()
    except HTTPException:
        db.rollback()
        raise

    return _reservation_out(reservation)
```

=== FILE: orders-api/requirements.txt ===
```text
fastapi==0.115.0
uvicorn[standard]==0.30.6
SQLAlchemy==2.0.35
psycopg[binary]==3.2.1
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

RUN useradd --create-home --uid 10001 appuser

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

=== FILE: orders-api/app/database.py ===
```python
import os
from collections.abc import Iterator

from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

DATABASE_URL = os.environ["DATABASE_URL"]

engine = create_engine(DATABASE_URL, pool_pre_ping=True, pool_size=10, max_overflow=10)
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
from datetime import datetime, timezone

from sqlalchemy import DateTime, ForeignKey, Integer, String
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .database import Base


class OrderStatus:
    PENDING = "PENDING"
    CONFIRMED = "CONFIRMED"
    REJECTED = "REJECTED"   # inventory said no (insufficient stock / invalid SKU)
    FAILED = "FAILED"       # inventory unreachable / internal error
    CANCELLED = "CANCELLED"


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Order(Base):
    __tablename__ = "orders"

    id: Mapped[str] = mapped_column(
        String(36), primary_key=True, default=lambda: str(uuid.uuid4())
    )
    customer_id: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    status: Mapped[str] = mapped_column(String(16), index=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )

    items: Mapped[list["OrderItem"]] = relationship(
        back_populates="order",
        cascade="all, delete-orphan",
        lazy="selectin",
    )


class OrderItem(Base):
    __tablename__ = "order_items"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    order_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("orders.id", ondelete="CASCADE"), index=True, nullable=False
    )
    sku: Mapped[str] = mapped_column(String(64), nullable=False)
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)

    order: Mapped[Order] = relationship(back_populates="items")
```

=== FILE: orders-api/app/schemas.py ===
```python
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class OrderLineIn(BaseModel):
    sku: str = Field(min_length=1, max_length=64)
    quantity: int = Field(gt=0)


class OrderCreate(BaseModel):
    customer_id: str = Field(min_length=1, max_length=64)
    items: list[OrderLineIn] = Field(min_length=1)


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
from typing import Any

import httpx


class InventoryError(Exception):
    """Base class for inventory interaction failures."""


class InsufficientStock(InventoryError):
    def __init__(self, detail: Any):
        super().__init__("insufficient stock")
        self.detail = detail


class InventoryRejected(InventoryError):
    """Inventory returned a 4xx other than 409 (e.g. unknown SKU, bad payload)."""

    def __init__(self, status_code: int, detail: Any):
        super().__init__(f"inventory rejected request ({status_code})")
        self.status_code = status_code
        self.detail = detail


class InventoryUnavailable(InventoryError):
    """Network error, timeout, or 5xx from inventory-api."""


def _extract_detail(resp: httpx.Response) -> Any:
    try:
        return resp.json().get("detail", resp.text)
    except ValueError:
        return resp.text


class InventoryClient:
    def __init__(self, base_url: str, timeout_seconds: float = 3.0):
        self._http = httpx.Client(
            base_url=base_url.rstrip("/"),
            timeout=httpx.Timeout(timeout_seconds),
            limits=httpx.Limits(max_connections=50, max_keepalive_connections=20),
        )

    def close(self) -> None:
        self._http.close()

    def _request(self, method: str, path: str, json: Any = None) -> httpx.Response:
        try:
            return self._http.request(method, path, json=json)
        except httpx.HTTPError as exc:
            raise InventoryUnavailable(str(exc)) from exc

    def reserve(self, reservation_id: str, items: list[dict]) -> None:
        resp = self._request(
            "POST",
            "/reservations",
            json={"reservation_id": reservation_id, "items": items},
        )
        if resp.status_code in (200, 201):
            return
        detail = _extract_detail(resp)
        if resp.status_code == 409:
            raise InsufficientStock(detail)
        if 400 <= resp.status_code < 500:
            raise InventoryRejected(resp.status_code, detail)
        raise InventoryUnavailable(f"inventory returned {resp.status_code}")

    def release(self, reservation_id: str) -> None:
        resp = self._request("POST", f"/reservations/{reservation_id}/release")
        if resp.status_code in (200, 404):  # 404: nothing was reserved -> no-op
            return
        raise InventoryUnavailable(f"release returned {resp.status_code}")
```

=== FILE: orders-api/app/main.py ===
```python
import logging
import os
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from .database import Base, engine, get_db
from .inventory_client import (
    InventoryClient,
    InventoryError,
    InventoryRejected,
    InventoryUnavailable,
    InsufficientStock,
)
from .models import Order, OrderItem, OrderStatus
from .schemas import OrderCreate, OrderOut

logger = logging.getLogger("orders-api")


@asynccontextmanager
async def lifespan(app: FastAPI):
    Base.metadata.create_all(bind=engine)
    app.state.inventory = InventoryClient(
        base_url=os.environ["INVENTORY_API_URL"],
        timeout_seconds=float(os.getenv("INVENTORY_TIMEOUT_SECONDS", "3")),
    )
    try:
        yield
    finally:
        app.state.inventory.close()


app = FastAPI(title="orders-api", version="1.0.0", lifespan=lifespan)


def get_inventory(request: Request) -> InventoryClient:
    return request.app.state.inventory


def _transition(db: Session, order: Order, new_status: str) -> None:
    order.status = new_status
    db.commit()


def _release_quietly(inventory: InventoryClient, order_id: str) -> None:
    try:
        inventory.release(order_id)
    except InventoryError:
        logger.exception(
            "failed to release reservation %s; manual reconciliation may be required",
            order_id,
        )


# ---------- health ----------

@app.get("/healthz")
def healthz() -> dict:
    return {"status": "ok"}


@app.get("/readyz")
def readyz(db: Session = Depends(get_db)) -> dict:
    try:
        db.execute(text("SELECT 1"))
    except Exception as exc:
        raise HTTPException(status_code=503, detail="database unavailable") from exc
    return {"status": "ready"}


# ---------- orders ----------

@app.post(
    "/orders",
    response_model=OrderOut,
    status_code=201,
    responses={
        409: {"description": "Insufficient stock"},
        422: {"description": "Inventory rejected the request"},
        502: {"description": "Inventory service unavailable"},
    },
)
def create_order(
    body: OrderCreate,
    db: Session = Depends(get_db),
    inventory: InventoryClient = Depends(get_inventory),
):
    # 1. Persist the order as PENDING first so it exists before we touch inventory.
    order = Order(
        customer_id=body.customer_id,
        status=OrderStatus.PENDING,
        items=[OrderItem(sku=i.sku, quantity=i.quantity) for i in body.items],
    )
    db.add(order)
    db.commit()
    db.refresh(order)

    # 2. Reserve stock in inventory-api. The order id doubles as the
    #    idempotency key, so retries are safe.
    line_payload = [{"sku": i.sku, "quantity": i.quantity} for i in body.items]
    try:
        inventory.reserve(order.id, line_payload)
    except InsufficientStock as exc:
        _transition(db, order, OrderStatus.REJECTED)
        raise HTTPException(
            status_code=409,
            detail={"message": "insufficient stock", "order_id": order.id, "inventory": exc.detail},
        )
    except InventoryRejected as exc:
        _transition(db, order, OrderStatus.REJECTED)
        raise HTTPException(
            status_code=422,
            detail={"message": "inventory rejected request", "order_id": order.id, "inventory": exc.detail},
        )
    except InventoryUnavailable:
        # The reservation may or may not have been applied (e.g. timeout after commit),
        # so attempt a best-effort release to avoid leaking stock.
        _transition(db, order, OrderStatus.FAILED)
        _release_quietly(inventory, order.id)
        raise HTTPException(
            status_code=502,
            detail={"message": "inventory service unavailable", "order_id": order.id},
        )

    # 3. Stock is reserved; mark the order CONFIRMED. If this fails, compensate.
    try:
        _transition(db, order, OrderStatus.CONFIRMED)
    except Exception:
        db.rollback()
        _release_quietly(inventory, order.id)
        raise

    return order


@app.get("/orders/{order_id}", response_model=OrderOut)
def get_order(order_id: str, db: Session = Depends(get_db)):
    order = db.get(Order, order_id)
    if order is None:
        raise HTTPException(status_code=404, detail="order not found")
    return order


@app.get("/orders", response_model=list[OrderOut])
def list_orders(
    customer_id: str | None = None,
    limit: int = Query(50, ge=1, le=200),
    db: Session = Depends(get_db),
):
    stmt = select(Order).order_by(Order.created_at.desc()).limit(limit)
    if customer_id:
        stmt = stmt.where(Order.customer_id == customer_id)
    return db.scalars(stmt).all()


@app.post(
    "/orders/{order_id}/cancel",
    response_model=OrderOut,
    responses={
        404: {"description": "Order not found"},
        409: {"description": "Order is not in a cancellable state"},
        502: {"description": "Inventory service unavailable"},
    },
)
def cancel_order(
    order_id: str,
    db: Session = Depends(get_db),
    inventory: InventoryClient = Depends(get_inventory),
):
    order = db.get(Order, order_id)
    if order is None:
        raise HTTPException(status_code=404, detail="order not found")
    if order.status == OrderStatus.CANCELLED:
        return order
    if order.status != OrderStatus.CONFIRMED:
        raise HTTPException(
            status_code=409,
            detail=f"cannot cancel order in status {order.status}",
        )

    try:
        inventory.release(order.id)
    except InventoryError as exc:
        raise HTTPException(status_code=502, detail="inventory service unavailable") from exc

    _transition(db, order, OrderStatus.CANCELLED)
    return order
```

=== FILE: k8s/00-namespace.yaml ===
```yaml
apiVersion: v1
kind: Namespace
metadata:
  name: orders-system
```

=== FILE: k8s/10-postgres.yaml ===
```yaml
# Credentials. Replace the password and manage via a secrets manager in production.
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
# Creates the second database on first initialization of the data volume.
# (POSTGRES_DB=orders creates the "orders" database via the StatefulSet env.)
apiVersion: v1
kind: ConfigMap
metadata:
  name: postgres-init
  namespace: orders-system
data:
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
  clusterIP: None   # headless: stable DNS name for the StatefulSet pod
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
          image: postgres:16-alpine
          imagePullPolicy: IfNotPresent
          ports:
            - name: postgres
              containerPort: 5432
          env:
            - name: POSTGRES_DB
              value: orders
            - name: PGDATA
              value: /var/lib/postgresql/data/pgdata
          envFrom:
            - secretRef:
                name: postgres-credentials
          volumeMounts:
            - name: data
              mountPath: /var/lib/postgresql/data
            - name: init
              mountPath: /docker-entrypoint-initdb.d
              readOnly: true
          readinessProbe:
            exec:
              command: ["sh", "-c", "pg_isready -U \"$POSTGRES_USER\" -d orders"]
            initialDelaySeconds: 5
            periodSeconds: 10
          livenessProbe:
            exec:
              command: ["sh", "-c", "pg_isready -U \"$POSTGRES_USER\" -d orders"]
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

=== FILE: k8s/20-inventory-api.yaml ===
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
        seccompProfile:
          type: RuntimeDefault
      containers:
        - name: inventory-api
          image: inventory-api:1.0.0
          imagePullPolicy: IfNotPresent
          ports:
            - name: http
              containerPort: 8000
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
            # $(VAR) expansion works because the variables above are defined first.
            # Use URL-safe passwords, or URL-encode special characters.
            - name: DATABASE_URL
              value: "postgresql+psycopg://$(POSTGRES_USER):$(POSTGRES_PASSWORD)@postgres:5432/inventory"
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

=== FILE: k8s/30-orders-api.yaml ===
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
        seccompProfile:
          type: RuntimeDefault
      containers:
        - name: orders-api
          image: orders-api:1.0.0
          imagePullPolicy: IfNotPresent
          ports:
            - name: http
              containerPort: 8000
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
            - name: DATABASE_URL
              value: "postgresql+psycopg://$(POSTGRES_USER):$(POSTGRES_PASSWORD)@postgres:5432/orders"
            # Cluster-internal address of inventory-api.
            - name: INVENTORY_API_URL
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
              cpu: 500m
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

## Running it

```bash
# 1. Build images (kind/minikube: load them into the cluster afterwards)
docker build -t inventory-api:1.0.0 ./inventory-api
docker build -t orders-api:1.0.0 ./orders-api
kind load docker-image inventory-api:1.0.0 orders-api:1.0.0   # if using kind

# 2. Deploy
kubectl apply -f k8s/

# 3. Seed inventory and place an order
kubectl -n orders-system port-forward svc/inventory-api 8001:8000 &
kubectl -n orders-system port-forward svc/orders-api 8002:8000 &

curl -X PUT localhost:8001/products/SKU-1 -H 'Content-Type: application/json' \
     -d '{"name":"Widget","quantity":10}'

curl -X POST localhost:8002/orders -H 'Content-Type: application/json' \
     -d '{"customer_id":"c-42","items":[{"sku":"SKU-1","quantity":3}]}'

curl localhost:8001/products/SKU-1    # quantity now 7
```

## Design notes

- **Order flow:** the order is persisted as `PENDING`, then stock is reserved via `POST /reservations` using the order ID as an idempotency key, then the order moves to `CONFIRMED`. Outcomes are `REJECTED` (409/422 from inventory), `FAILED` (inventory unreachable, with best-effort release), or `CANCELLED` via `POST /orders/{id}/cancel`.
- **Consistency:** inventory reservation is atomic within one Postgres transaction using `SELECT ... FOR UPDATE` in sorted SKU order to prevent deadlocks. Each service has its own database on the same Postgres instance, so no service reads another's tables.
- **Known limitations:** tables are created with `create_all` at startup, which is fine for a demo but should be replaced by Alembic migrations in production. Several replicas starting simultaneously can race on table creation, and the losing pods will restart and then succeed. There is no retry queue for `FAILED` orders; a reconciliation job would be the next step. The database password is interpolated into `DATABASE_URL`, so it must be URL-safe or URL-encoded.