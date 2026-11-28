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
import time
import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

import httpx
from fastapi import FastAPI, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import DateTime, Integer, Numeric, String, create_engine, func
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column

app = FastAPI(title="Orders API", version="1.0.0")


def database_url() -> str:
    return os.getenv(
        "DATABASE_URL",
        "postgresql+psycopg2://app:app@localhost:5432/appdb",
    )


engine = create_engine(database_url(), pool_pre_ping=True)


class Base(DeclarativeBase):
    pass


class Order(Base):
    __tablename__ = "orders"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    total: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    items: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class OrderItem(BaseModel):
    sku: str = Field(min_length=1, max_length=100)
    quantity: int = Field(gt=0, le=10000)
    unit_price: Decimal | None = Field(default=None, ge=0)


class CreateOrderRequest(BaseModel):
    items: list[OrderItem] = Field(min_length=1)


class OrderResponse(BaseModel):
    id: uuid.UUID
    status: str
    total: Decimal
    items: list[dict[str, Any]]
    created_at: datetime


def initialize_database() -> None:
    for attempt in range(30):
        try:
            Base.metadata.create_all(engine)
            return
        except Exception:
            if attempt == 29:
                raise
            time.sleep(2)


@app.on_event("startup")
def startup() -> None:
    initialize_database()


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/ready")
def ready() -> dict[str, str]:
    with Session(engine) as session:
        session.execute(func.now().select())
    return {"status": "ready"}


@app.post(
    "/orders",
    response_model=OrderResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_order(request: CreateOrderRequest) -> Order:
    inventory_url = os.getenv(
        "INVENTORY_API_URL",
        "http://localhost:8001",
    ).rstrip("/")

    reservation_items = [
        {"sku": item.sku, "quantity": item.quantity}
        for item in request.items
    ]

    try:
        with httpx.Client(timeout=5.0) as client:
            response = client.post(
                f"{inventory_url}/inventory/reserve",
                json={"items": reservation_items},
            )
    except httpx.HTTPError as exc:
        raise HTTPException(
            status_code=503,
            detail="Inventory service is unavailable",
        ) from exc

    if response.status_code == 409:
        raise HTTPException(status_code=409, detail=response.json().get("detail"))
    if response.status_code >= 400:
        raise HTTPException(
            status_code=502,
            detail="Inventory service rejected the reservation",
        )

    reservation = response.json()
    reserved_items = reservation["items"]
    total = sum(
        Decimal(str(item["unit_price"])) * int(item["quantity"])
        for item in reserved_items
    )

    order = Order(
        id=uuid.uuid4(),
        status="confirmed",
        total=total,
        items=reserved_items,
    )

    try:
        with Session(engine) as session:
            session.add(order)
            session.commit()
            session.refresh(order)
            return order
    except Exception as exc:
        # Compensate for a reservation if order persistence fails.
        try:
            with httpx.Client(timeout=5.0) as client:
                client.post(
                    f"{inventory_url}/inventory/release",
                    json={"items": reservation_items},
                )
        finally:
            raise HTTPException(
                status_code=500,
                detail="Order could not be persisted",
            ) from exc


@app.get("/orders/{order_id}", response_model=OrderResponse)
def get_order(order_id: uuid.UUID) -> Order:
    with Session(engine) as session:
        order = session.get(Order, order_id)
        if not order:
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
import time
from decimal import Decimal
from typing import Any

from fastapi import FastAPI, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import Integer, Numeric, String, create_engine, select
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column

app = FastAPI(title="Inventory API", version="1.0.0")


def database_url() -> str:
    return os.getenv(
        "DATABASE_URL",
        "postgresql+psycopg2://app:app@localhost:5432/appdb",
    )


engine = create_engine(database_url(), pool_pre_ping=True)


class Base(DeclarativeBase):
    pass


class InventoryItem(Base):
    __tablename__ = "inventory_items"

    sku: Mapped[str] = mapped_column(String(100), primary_key=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    unit_price: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)


class InventoryItemRequest(BaseModel):
    sku: str = Field(min_length=1, max_length=100)
    name: str = Field(min_length=1, max_length=255)
    quantity: int = Field(ge=0)
    unit_price: Decimal = Field(ge=0)


class InventoryRequestItem(BaseModel):
    sku: str = Field(min_length=1, max_length=100)
    quantity: int = Field(gt=0)


class ReservationRequest(BaseModel):
    items: list[InventoryRequestItem] = Field(min_length=1)


def initialize_database() -> None:
    for attempt in range(30):
        try:
            Base.metadata.create_all(engine)
            with Session(engine) as session:
                if session.get(InventoryItem, "SKU-1") is None:
                    session.add(
                        InventoryItem(
                            sku="SKU-1",
                            name="Example product",
                            quantity=100,
                            unit_price=Decimal("19.99"),
                        )
                    )
                    session.commit()
            return
        except Exception:
            if attempt == 29:
                raise
            time.sleep(2)


@app.on_event("startup")
def startup() -> None:
    initialize_database()


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/ready")
def ready() -> dict[str, str]:
    with Session(engine) as session:
        session.execute(select(InventoryItem).limit(1))
    return {"status": "ready"}


@app.post("/inventory/items", status_code=status.HTTP_201_CREATED)
def create_inventory_item(request: InventoryItemRequest) -> dict[str, Any]:
    with Session(engine) as session:
        if session.get(InventoryItem, request.sku):
            raise HTTPException(status_code=409, detail="SKU already exists")

        item = InventoryItem(**request.model_dump())
        session.add(item)
        session.commit()
        return request.model_dump()


@app.get("/inventory/items")
def list_inventory() -> list[dict[str, Any]]:
    with Session(engine) as session:
        items = session.scalars(select(InventoryItem)).all()
        return [
            {
                "sku": item.sku,
                "name": item.name,
                "quantity": item.quantity,
                "unit_price": item.unit_price,
            }
            for item in items
        ]


@app.post("/inventory/reserve")
def reserve_inventory(request: ReservationRequest) -> dict[str, Any]:
    with Session(engine) as session:
        reserved: list[dict[str, Any]] = []

        # Lock every requested row before checking or changing stock.
        for requested in request.items:
            item = session.execute(
                select(InventoryItem)
                .where(InventoryItem.sku == requested.sku)
                .with_for_update()
            ).scalar_one_or_none()

            if item is None:
                raise HTTPException(
                    status_code=409,
                    detail=f"Unknown SKU: {requested.sku}",
                )

            if item.quantity < requested.quantity:
                raise HTTPException(
                    status_code=409,
                    detail=f"Insufficient inventory for SKU: {requested.sku}",
                )

            item.quantity -= requested.quantity
            reserved.append(
                {
                    "sku": item.sku,
                    "quantity": requested.quantity,
                    "unit_price": item.unit_price,
                }
            )

        session.commit()
        return {"items": reserved}


@app.post("/inventory/release")
def release_inventory(request: ReservationRequest) -> dict[str, str]:
    with Session(engine) as session:
        for requested in request.items:
            item = session.execute(
                select(InventoryItem)
                .where(InventoryItem.sku == requested.sku)
                .with_for_update()
            ).scalar_one_or_none()

            if item is not None:
                item.quantity += requested.quantity

        session.commit()
        return {"status": "released"}
```

=== FILE: docker-compose.yml ===
```yaml
services:
  postgres:
    image: postgres:16-alpine
    environment:
      POSTGRES_DB: appdb
      POSTGRES_USER: app
      POSTGRES_PASSWORD: app
    ports:
      - "5432:5432"
    volumes:
      - postgres-data:/var/lib/postgresql/data
    healthcheck:
      test: ["CMD-SHELL", "pg_isready -U app -d appdb"]
      interval: 5s
      timeout: 5s
      retries: 10

  inventory-api:
    build: ./inventory-api
    environment:
      DATABASE_URL: postgresql+psycopg2://app:app@postgres:5432/appdb
    depends_on:
      postgres:
        condition: service_healthy
    ports:
      - "8001:8001"

  orders-api:
    build: ./orders-api
    environment:
      DATABASE_URL: postgresql+psycopg2://app:app@postgres:5432/appdb
      INVENTORY_API_URL: http://inventory-api:8001
    depends_on:
      postgres:
        condition: service_healthy
      inventory-api:
        condition: service_started
    ports:
      - "8000:8000"

volumes:
  postgres-data:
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
  POSTGRES_PASSWORD: change-me-in-production
  POSTGRES_DB: appdb
---
apiVersion: v1
kind: PersistentVolumeClaim
metadata:
  name: postgres-data
  namespace: commerce
spec:
  accessModes:
    - ReadWriteOnce
  resources:
    requests:
      storage: 5Gi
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
              command: [" sh", "-c", "pg_isready -U \"$POSTGRES_USER\" -d \"$POSTGRES_DB\""]
            initialDelaySeconds: 5
            periodSeconds: 5
          livenessProbe:
            exec:
              command: [" sh", "-c", "pg_isready -U \"$POSTGRES_USER\" -d \"$POSTGRES_DB\""]
            initialDelaySeconds: 15
            periodSeconds: 10
      volumes:
        - name: postgres-data
          persistentVolumeClaim:
            claimName: postgres-data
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
    - port: 5432
      targetPort: 5432
```

=== FILE: k8s/services.yaml ===
```yaml
apiVersion: v1
kind: Secret
metadata:
  name: app-database-secret
  namespace: commerce
type: Opaque
stringData:
  DATABASE_URL: postgresql+psycopg2://app:change-me-in-production@postgres:5432/appdb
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
          image: your-registry/inventory-api:latest
          imagePullPolicy: IfNotPresent
          ports:
            - containerPort: 8001
          env:
            - name: DATABASE_URL
              valueFrom:
                secretKeyRef:
                  name: app-database-secret
                  key: DATABASE_URL
          readinessProbe:
            httpGet:
              path: /ready
              port: 8001
            initialDelaySeconds: 10
            periodSeconds: 10
          livenessProbe:
            httpGet:
              path: /health
              port: 8001
            initialDelaySeconds: 15
            periodSeconds: 15
---
apiVersion: v1
kind: Service
metadata:
  name: inventory-api
  namespace: commerce
spec:
  selector:
    app: inventory-api
  ports:
    - port: 8001
      targetPort: 8001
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
          image: your-registry/orders-api:latest
          imagePullPolicy: IfNotPresent
          ports:
            - containerPort: 8000
          env:
            - name: DATABASE_URL
              valueFrom:
                secretKeyRef:
                  name: app-database-secret
                  key: DATABASE_URL
            - name: INVENTORY_API_URL
              value: http://inventory-api:8001
          readinessProbe:
            httpGet:
              path: /ready
              port: 8000
            initialDelaySeconds: 10
            periodSeconds: 10
          livenessProbe:
            httpGet:
              path: /health
              port: 8000
            initialDelaySeconds: 15
            periodSeconds: 15
---
apiVersion: v1
kind: Service
metadata:
  name: orders-api
  namespace: commerce
spec:
  type: ClusterIP
  selector:
    app: orders-api
  ports:
    - port: 8000
      targetPort: 8000
```

=== FILE: README.md ===
```markdown
# Orders and Inventory Microservices

This project contains:

- `orders-api`: creates and retrieves orders.
- `inventory-api`: manages stock and atomically reserves/releases inventory.
- PostgreSQL: shared persistence database.

## Run locally with Docker Compose

```bash
docker compose up --build
```

The APIs will be available at:

- Orders API: http://localhost:8000
- Inventory API: http://localhost:8001
- Orders OpenAPI docs: http://localhost:8000/docs
- Inventory OpenAPI docs: http://localhost:8001/docs

A sample inventory item is created automatically:

```text
SKU-1, Example product, quantity 100, unit price 19.99
```

Create an order:

```bash
curl -X POST http://localhost:8000/orders \
  -H 'Content-Type: application/json' \
  -d '{
    "items": [
      {
        "sku": "SKU-1",
        "quantity": 2
      }
    ]
  }'
```

## Build container images

```bash
docker build -t your-registry/orders-api:latest ./orders-api
docker build -t your-registry/inventory-api:latest ./inventory-api
docker push your-registry/orders-api:latest
docker push your-registry/inventory-api:latest
```

Update the image names in `k8s/services.yaml` before deploying.

## Deploy to Kubernetes

```bash
kubectl apply -f k8s/namespace.yaml
kubectl apply -f k8s/postgres.yaml
kubectl apply -f k8s/services.yaml
```

For production, replace the example database credentials and use a managed PostgreSQL instance or a properly configured PostgreSQL operator.
```