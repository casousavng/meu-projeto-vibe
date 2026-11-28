=== FILE: orders-api/requirements.txt ===
```text
fastapi==0.115.6
uvicorn[standard]==0.34.0
SQLAlchemy==2.0.36
psycopg2-binary==2.9.10
httpx==0.28.1
pydantic==2.10.4
```

=== FILE: orders-api/Dockerfile ===
```dockerfile
FROM python:3.12-slim

WORKDIR /app

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app

EXPOSE 8000

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
```

=== FILE: orders-api/app/main.py ===
```python
import os
from datetime import datetime
from decimal import Decimal
from typing import Any

import httpx
from fastapi import Depends, FastAPI, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import DateTime, Integer, JSON, Numeric, String, create_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker


DATABASE_URL = os.getenv(
    "DATABASE_URL",
    "postgresql+psycopg2://app:app@localhost:5432/app",
)
INVENTORY_API_URL = os.getenv(
    "INVENTORY_API_URL",
    "http://localhost:8001",
).rstrip("/")

engine = create_engine(DATABASE_URL, pool_pre_ping=True)
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)


class Base(DeclarativeBase):
    pass


class Order(Base):
    __tablename__ = "orders"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    status: Mapped[str] = mapped_column(String(32), default="confirmed")
    total: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    items: Mapped[list[dict[str, Any]]] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, default=datetime.utcnow, nullable=False
    )


class OrderItem(BaseModel):
    sku: str = Field(min_length=1, max_length=100)
    quantity: int = Field(gt=0, le=10000)


class CreateOrderRequest(BaseModel):
    items: list[OrderItem] = Field(min_length=1)


class OrderResponse(BaseModel):
    id: int
    status: str
    total: Decimal
    items: list[dict[str, Any]]
    created_at: datetime


app = FastAPI(title="Orders API", version="1.0.0")


@app.on_event("startup")
def startup() -> None:
    Base.metadata.create_all(bind=engine)


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post(
    "/orders",
    response_model=OrderResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_order(
    request: CreateOrderRequest,
    db: Session = Depends(get_db),
) -> Order:
    payload = {"items": [item.model_dump() for item in request.items]}

    try:
        with httpx.Client(timeout=10.0) as client:
            reservation_response = client.post(
                f"{INVENTORY_API_URL}/inventory/reserve",
                json=payload,
            )
    except httpx.HTTPError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Inventory service is unavailable",
        ) from exc

    if reservation_response.status_code != 200:
        try:
            detail = reservation_response.json().get(
                "detail", "Unable to reserve inventory"
            )
        except ValueError:
            detail = "Unable to reserve inventory"

        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=detail,
        )

    reservation = reservation_response.json()
    order_items = reservation["items"]
    total = Decimal(str(reservation["total"]))

    order = Order(
        status="confirmed",
        total=total,
        items=order_items,
    )

    try:
        db.add(order)
        db.commit()
        db.refresh(order)
    except Exception:
        db.rollback()

        # Best-effort compensation if order persistence fails.
        try:
            with httpx.Client(timeout=10.0) as client:
                client.post(
                    f"{INVENTORY_API_URL}/inventory/release",
                    json={"items": payload["items"]},
                )
        finally:
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Order could not be persisted",
            )

    return order


@app.get("/orders/{order_id}", response_model=OrderResponse)
def get_order(order_id: int, db: Session = Depends(get_db)) -> Order:
    order = db.get(Order, order_id)
    if order is None:
        raise HTTPException(status_code=404, detail="Order not found")
    return order
```

=== FILE: inventory-api/requirements.txt ===
```text
fastapi==0.115.6
uvicorn[standard]==0.34.0
SQLAlchemy==2.0.36
psycopg2-binary==2.9.10
pydantic==2.10.4
```

=== FILE: inventory-api/Dockerfile ===
```dockerfile
FROM python:3.12-slim

WORKDIR /app

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app

EXPOSE 8001

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8001"]
```

=== FILE: inventory-api/app/main.py ===
```python
import os
from decimal import Decimal
from typing import Any

from fastapi import Depends, FastAPI, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import Integer, Numeric, String, create_engine, select
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker


DATABASE_URL = os.getenv(
    "DATABASE_URL",
    "postgresql+psycopg2://app:app@localhost:5432/app",
)

engine = create_engine(DATABASE_URL, pool_pre_ping=True)
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)


class Base(DeclarativeBase):
    pass


class InventoryItem(Base):
    __tablename__ = "inventory_items"

    sku: Mapped[str] = mapped_column(String(100), primary_key=True)
    name: Mapped[str] = mapped_column(String(255))
    price: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    stock: Mapped[int] = mapped_column(Integer, default=0)
    reserved: Mapped[int] = mapped_column(Integer, default=0)


class ItemRequest(BaseModel):
    sku: str = Field(min_length=1, max_length=100)
    quantity: int = Field(gt=0, le=10000)


class ReserveRequest(BaseModel):
    items: list[ItemRequest] = Field(min_length=1)


class CreateInventoryItemRequest(BaseModel):
    sku: str = Field(min_length=1, max_length=100)
    name: str = Field(min_length=1, max_length=255)
    price: Decimal = Field(gt=0)
    stock: int = Field(ge=0)


class InventoryItemResponse(BaseModel):
    sku: str
    name: str
    price: Decimal
    stock: int
    reserved: int


class ReservationResponse(BaseModel):
    items: list[dict[str, Any]]
    total: Decimal


app = FastAPI(title="Inventory API", version="1.0.0")


@app.on_event("startup")
def startup() -> None:
    Base.metadata.create_all(bind=engine)


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post(
    "/inventory/items",
    response_model=InventoryItemResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_inventory_item(
    request: CreateInventoryItemRequest,
    db: Session = Depends(get_db),
) -> InventoryItem:
    item = db.get(InventoryItem, request.sku)
    if item is not None:
        raise HTTPException(status_code=409, detail="SKU already exists")

    item = InventoryItem(
        sku=request.sku,
        name=request.name,
        price=request.price,
        stock=request.stock,
        reserved=0,
    )
    db.add(item)
    db.commit()
    db.refresh(item)
    return item


@app.get(
    "/inventory/items/{sku}",
    response_model=InventoryItemResponse,
)
def get_inventory_item(sku: str, db: Session = Depends(get_db)) -> InventoryItem:
    item = db.get(InventoryItem, sku)
    if item is None:
        raise HTTPException(status_code=404, detail="SKU not found")
    return item


@app.post("/inventory/reserve", response_model=ReservationResponse)
def reserve_inventory(
    request: ReserveRequest,
    db: Session = Depends(get_db),
) -> ReservationResponse:
    # Lock rows in a stable order to reduce deadlock risk for multi-item orders.
    requested = sorted(request.items, key=lambda item: item.sku)
    locked_items: dict[str, InventoryItem] = {}

    for requested_item in requested:
        if requested_item.sku in locked_items:
            continue

        item = db.execute(
            select(InventoryItem)
            .where(InventoryItem.sku == requested_item.sku)
            .with_for_update()
        ).scalar_one_or_none()

        if item is None:
            db.rollback()
            raise HTTPException(
                status_code=409,
                detail=f"SKU not found: {requested_item.sku}",
            )

        locked_items[requested_item.sku] = item

    quantities: dict[str, int] = {}
    for requested_item in request.items:
        quantities[requested_item.sku] = (
            quantities.get(requested_item.sku, 0) + requested_item.quantity
        )

    for sku, quantity in quantities.items():
        item = locked_items[sku]
        available = item.stock - item.reserved
        if available < quantity:
            db.rollback()
            raise HTTPException(
                status_code=409,
                detail=f"Insufficient inventory for SKU {sku}",
            )

    response_items: list[dict[str, Any]] = []
    total = Decimal("0.00")

    for sku, quantity in quantities.items():
        item = locked_items[sku]
        item.reserved += quantity
        line_total = item.price * quantity
        total += line_total

        response_items.append(
            {
                "sku": item.sku,
                "name": item.name,
                "quantity": quantity,
                "unit_price": str(item.price),
                "line_total": str(line_total),
            }
        )

    db.commit()
    return ReservationResponse(items=response_items, total=total)


@app.post("/inventory/release")
def release_inventory(
    request: ReserveRequest,
    db: Session = Depends(get_db),
) -> dict[str, str]:
    quantities: dict[str, int] = {}
    for requested_item in request.items:
        quantities[requested_item.sku] = (
            quantities.get(requested_item.sku, 0) + requested_item.quantity
        )

    for sku, quantity in quantities.items():
        item = db.execute(
            select(InventoryItem)
            .where(InventoryItem.sku == sku)
            .with_for_update()
        ).scalar_one_or_none()

        if item is None:
            continue

        item.reserved = max(0, item.reserved - quantity)

    db.commit()
    return {"status": "released"}
```

=== FILE: postgres/init.sql ===
```sql
CREATE DATABASE app;
```

=== FILE: k8s/namespace.yaml ===
```yaml
apiVersion: v1
kind: Namespace
metadata:
  name: commerce
```

=== FILE: k8s/postgres.yaml ===
```yaml
apiVersion: v1
kind: Secret
metadata:
  name: postgres-secret
  namespace: commerce
type: Opaque
stringData:
  POSTGRES_USER: app
  POSTGRES_PASSWORD: app
  POSTGRES_DB: app
---
apiVersion: v1
kind: Service
metadata:
  name: postgres
  namespace: commerce
spec:
  selector:
    app: postgres
  ports:
    - name: postgres
      port: 5432
      targetPort: 5432
---
apiVersion: apps/v1
kind: Deployment
metadata:
  name: postgres
  namespace: commerce
spec:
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
          ports:
            - containerPort: 5432
          envFrom:
            - secretRef:
                name: postgres-secret
          volumeMounts:
            - name: postgres-data
              mountPath: /var/lib/postgresql/data
          readinessProbe:
            exec:
              command:
                - sh
                - -c
                - pg_isready -U "$POSTGRES_USER" -d "$POSTGRES_DB"
            initialDelaySeconds: 5
            periodSeconds: 5
      volumes:
        - name: postgres-data
          emptyDir: {}
```

=== FILE: k8s/inventory-api.yaml ===
```yaml
apiVersion: v1
kind: Service
metadata:
  name: inventory-api
  namespace: commerce
spec:
  selector:
    app: inventory-api
  ports:
    - name: http
      port: 8001
      targetPort: 8001
---
apiVersion: apps/v1
kind: Deployment
metadata:
  name: inventory-api
  namespace: commerce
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
            - containerPort: 8001
          env:
            - name: DATABASE_URL
              value: postgresql+psycopg2://app:app@postgres:5432/app
          readinessProbe:
            httpGet:
              path: /health
              port: 8001
            initialDelaySeconds: 10
            periodSeconds: 5
          livenessProbe:
            httpGet:
              path: /health
              port: 8001
            initialDelaySeconds: 20
            periodSeconds: 10
```

=== FILE: k8s/orders-api.yaml ===
```yaml
apiVersion: v1
kind: Service
metadata:
  name: orders-api
  namespace: commerce
spec:
  selector:
    app: orders-api
  ports:
    - name: http
      port: 8000
      targetPort: 8000
  type: LoadBalancer
---
apiVersion: apps/v1
kind: Deployment
metadata:
  name: orders-api
  namespace: commerce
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
            - containerPort: 8000
          env:
            - name: DATABASE_URL
              value: postgresql+psycopg2://app:app@postgres:5432/app
            - name: INVENTORY_API_URL
              value: http://inventory-api:8001
          readinessProbe:
            httpGet:
              path: /health
              port: 8000
            initialDelaySeconds: 10
            periodSeconds: 5
          livenessProbe:
            httpGet:
              path: /health
              port: 8000
            initialDelaySeconds: 20
            periodSeconds: 10
```

=== FILE: k8s/kustomization.yaml ===
```yaml
apiVersion: kustomize.config.k8s.io/v1beta1
kind: Kustomization

namespace: commerce

resources:
  - namespace.yaml
  - postgres.yaml
  - inventory-api.yaml
  - orders-api.yaml
```

=== FILE: README.md ===
```markdown
# Orders and Inventory Microservices

This project contains two FastAPI services:

- `orders-api`: creates and retrieves orders.
- `inventory-api`: manages inventory and atomically reserves/releases stock.
- PostgreSQL: shared persistence database.

## Local Docker builds

Build the images:

```bash
docker build -t orders-api:latest ./orders-api
docker build -t inventory-api:latest ./inventory-api
```

Run PostgreSQL:

```bash
docker run --name commerce-postgres \
  -e POSTGRES_USER=app \
  -e POSTGRES_PASSWORD=app \
  -e POSTGRES_DB=app \
  -p 5432:5432 \
  -d postgres:16-alpine
```

Run the inventory service:

```bash
docker run --rm -p 8001:8001 \
  -e DATABASE_URL=postgresql+psycopg2://app:app@host.docker.internal:5432/app \
  inventory-api:latest
```

Run the orders service:

```bash
docker run --rm -p 8000:8000 \
  -e DATABASE_URL=postgresql+psycopg2://app:app@host.docker.internal:5432/app \
  -e INVENTORY_API_URL=http://host.docker.internal:8001 \
  orders-api:latest
```

Create inventory:

```bash
curl -X POST http://localhost:8001/inventory/items \
  -H 'content-type: application/json' \
  -d '{"sku":"book-1","name":"Example Book","price":"19.99","stock":10}'
```

Create an order:

```bash
curl -X POST http://localhost:8000/orders \
  -H 'content-type: application/json' \
  -d '{"items":[{"sku":"book-1","quantity":2}]}'
```

## Kubernetes

Build or load the images into the cluster, then apply the manifests:

```bash
kubectl apply -k k8s
```

The PostgreSQL deployment uses `emptyDir` for simplicity. Replace it with a persistent volume or a managed PostgreSQL instance for production.
```