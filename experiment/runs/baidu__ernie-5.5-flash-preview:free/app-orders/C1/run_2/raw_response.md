=== FILE: README.md ===
```markdown
# Two-Service FastAPI + PostgreSQL System

Services:
- `orders-api`: accepts orders, reserves stock via `inventory-api`, persists orders in PostgreSQL.
- `inventory-api`: manages stock and reservations in PostgreSQL.

## Build images

```bash
docker build -t orders-api:latest ./orders-api
docker build -t inventory-api:latest ./inventory-api
```

For local Kubernetes with Minikube:

```bash
eval $(minikube docker-env)
docker build -t orders-api:latest ./orders-api
docker build -t inventory-api:latest ./inventory-api
```

## Deploy to Kubernetes

```bash
kubectl apply -f k8s/
kubectl -n microservices get pods
```

## Seed inventory

```bash
kubectl -n microservices port-forward svc/inventory-api 18000:8000
curl -X POST http://localhost:18000/items \
  -H 'Content-Type: application/json' \
  -d '{"sku":"SKU-1","stock":10}'
```

## Create an order

```bash
kubectl -n microservices port-forward svc/orders-api 18001:8000
curl -X POST http://localhost:18001/orders \
  -H 'Content-Type: application/json' \
  -d '{"customer_id":"cust-1","items":[{"sku":"SKU-1","quantity":2}]}'
```
```

=== FILE: orders-api/requirements.txt ===
```text
fastapi==0.115.6
uvicorn[standard]==0.34.0
sqlalchemy[asyncio]==2.0.36
asyncpg==0.30.0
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

RUN useradd --create-home --uid 10001 appuser
USER appuser

EXPOSE 8000

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
```

=== FILE: orders-api/app/__init__.py ===
```python
```

=== FILE: orders-api/app/db.py ===
```python
import os

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase

DATABASE_URL = os.getenv(
    "DATABASE_URL",
    "postgresql+asyncpg://orders:orders@localhost:5432/orders_db",
)

engine = create_async_engine(DATABASE_URL, pool_pre_ping=True)
SessionLocal = async_sessionmaker(engine, expire_on_commit=False)


class Base(DeclarativeBase):
    pass


async def get_db() -> AsyncSession:
    async with SessionLocal() as session:
        yield session
```

=== FILE: orders-api/app/models.py ===
```python
from datetime import datetime

from sqlalchemy import JSON, DateTime, Integer, String, func
from sqlalchemy.orm import Mapped, mapped_column

from .db import Base


class Order(Base):
    __tablename__ = "orders"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    customer_id: Mapped[str] = mapped_column(String(255), index=True)
    status: Mapped[str] = mapped_column(String(50), default="created")
    total_quantity: Mapped[int] = mapped_column(Integer, default=0)
    items: Mapped[list[dict]] = mapped_column(JSON, default=list)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
    )
```

=== FILE: orders-api/app/main.py ===
```python
import os
import uuid
from contextlib import asynccontextmanager
from datetime import datetime
from urllib.parse import quote

import httpx
from fastapi import Depends, FastAPI, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from .db import Base, engine, get_db
from .models import Order

INVENTORY_API_URL = os.getenv("INVENTORY_API_URL", "http://inventory-api:8000")
HTTP_TIMEOUT = float(os.getenv("HTTP_TIMEOUT", "5"))


@asynccontextmanager
async def lifespan(app: FastAPI):
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield


app = FastAPI(title="orders-api", lifespan=lifespan)


class OrderItemInput(BaseModel):
    sku: str = Field(min_length=1, max_length=128)
    quantity: int = Field(gt=0)


class OrderCreate(BaseModel):
    customer_id: str = Field(min_length=1, max_length=255)
    items: list[OrderItemInput] = Field(min_length=1)


class OrderOut(BaseModel):
    id: int
    customer_id: str
    status: str
    total_quantity: int
    items: list[dict]
    created_at: datetime


@app.get("/health")
async def health():
    return {"status": "ok"}


async def reserve_item(
    client: httpx.AsyncClient,
    sku: str,
    quantity: int,
    reservation_id: str,
) -> None:
    url = f"{INVENTORY_API_URL}/items/{quote(sku, safe='')}/reserve"
    resp = await client.post(
        url,
        json={"quantity": quantity, "reservation_id": reservation_id},
    )
    if resp.status_code >= 400:
        try:
            detail = resp.json().get("detail", resp.text)
        except Exception:
            detail = resp.text
        raise HTTPException(
            status_code=resp.status_code,
            detail=f"inventory reservation failed for {sku}: {detail}",
        )


async def release_reservation(client: httpx.AsyncClient, reservation_id: str) -> None:
    try:
        await client.post(
            f"{INVENTORY_API_URL}/reservations/{reservation_id}/release"
        )
    except httpx.HTTPError:
        # Best-effort compensation.
        pass


@app.post("/orders", response_model=OrderOut, status_code=201)
async def create_order(
    payload: OrderCreate,
    db: AsyncSession = Depends(get_db),
):
    reservations: list[str] = []
    total_quantity = sum(item.quantity for item in payload.items)

    async with httpx.AsyncClient(timeout=HTTP_TIMEOUT) as client:
        for item in payload.items:
            reservation_id = str(uuid.uuid4())
            try:
                await reserve_item(
                    client,
                    item.sku,
                    item.quantity,
                    reservation_id,
                )
            except HTTPException:
                for rid in reservations:
                    await release_reservation(client, rid)
                raise
            except httpx.HTTPError as exc:
                for rid in reservations:
                    await release_reservation(client, rid)
                raise HTTPException(
                    status_code=503,
                    detail=f"inventory-api unavailable: {exc}",
                ) from exc
            reservations.append(reservation_id)

        order = Order(
            customer_id=payload.customer_id,
            status="created",
            total_quantity=total_quantity,
            items=[
                {
                    "sku": item.sku,
                    "quantity": item.quantity,
                    "reservation_id": rid,
                }
                for item, rid in zip(payload.items, reservations)
            ],
        )
        db.add(order)

        try:
            await db.commit()
        except Exception as exc:
            await db.rollback()
            for rid in reservations:
                await release_reservation(client, rid)
            raise HTTPException(
                status_code=500,
                detail="failed to persist order",
            ) from exc

        await db.refresh(order)

    return order


@app.get("/orders/{order_id}", response_model=OrderOut)
async def get_order(order_id: int, db: AsyncSession = Depends(get_db)):
    order = await db.get(Order, order_id)
    if order is None:
        raise HTTPException(status_code=404, detail="order not found")
    return order


@app.get("/orders", response_model=list[OrderOut])
async def list_orders(db: AsyncSession = Depends(get_db)):
    result = await db.execute(
        select(Order).order_by(Order.id.desc()).limit(100)
    )
    return list(result.scalars().all())
```

=== FILE: inventory-api/requirements.txt ===
```text
fastapi==0.115.6
uvicorn[standard]==0.34.0
sqlalchemy[asyncio]==2.0.36
asyncpg==0.30.0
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

RUN useradd --create-home --uid 10001 appuser
USER appuser

EXPOSE 8000

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
```

=== FILE: inventory-api/app/__init__.py ===
```python
```

=== FILE: inventory-api/app/db.py ===
```python
import os

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase

DATABASE_URL = os.getenv(
    "DATABASE_URL",
    "postgresql+asyncpg://inventory:inventory@localhost:5432/inventory_db",
)

engine = create_async_engine(DATABASE_URL, pool_pre_ping=True)
SessionLocal = async_sessionmaker(engine, expire_on_commit=False)


class Base(DeclarativeBase):
    pass


async def get_db() -> AsyncSession:
    async with SessionLocal() as session:
        yield session
```

=== FILE: inventory-api/app/models.py ===
```python
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Integer, String, func
from sqlalchemy.orm import Mapped, mapped_column

from .db import Base


class Item(Base):
    __tablename__ = "items"

    sku: Mapped[str] = mapped_column(String(128), primary_key=True)
    stock: Mapped[int] = mapped_column(Integer, default=0)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
    )


class Reservation(Base):
    __tablename__ = "reservations"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    sku: Mapped[str] = mapped_column(
        String(128),
        ForeignKey("items.sku"),
        index=True,
    )
    quantity: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
    )
```

=== FILE: inventory-api/app/main.py ===
```python
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from .db import Base, engine, get_db
from .models import Item, Reservation


@asynccontextmanager
async def lifespan(app: FastAPI):
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield


app = FastAPI(title="inventory-api", lifespan=lifespan)


class ItemCreate(BaseModel):
    sku: str = Field(min_length=1, max_length=128)
    stock: int = Field(ge=0)


class ItemOut(BaseModel):
    sku: str
    stock: int


class ReserveRequest(BaseModel):
    quantity: int = Field(gt=0)
    reservation_id: str = Field(min_length=1, max_length=36)


@app.get("/health")
async def health():
    return {"status": "ok"}


@app.post("/items", response_model=ItemOut)
async def upsert_item(
    payload: ItemCreate,
    db: AsyncSession = Depends(get_db),
):
    item = await db.get(Item, payload.sku)
    if item is None:
        item = Item(sku=payload.sku, stock=payload.stock)
        db.add(item)
    else:
        item.stock = payload.stock

    await db.commit()
    await db.refresh(item)
    return item


@app.get("/items/{sku}", response_model=ItemOut)
async def get_item(sku: str, db: AsyncSession = Depends(get_db)):
    item = await db.get(Item, sku)
    if item is None:
        raise HTTPException(status_code=404, detail="item not found")
    return item


@app.post("/items/{sku}/reserve", response_model=ItemOut)
async def reserve_item(
    sku: str,
    payload: ReserveRequest,
    db: AsyncSession = Depends(get_db),
):
    existing = await db.get(Reservation, payload.reservation_id)
    if existing is not None:
        if existing.sku == sku and existing.quantity == payload.quantity:
            item = await db.get(Item, sku)
            if item is None:
                raise HTTPException(status_code=404, detail="item not found")
            return item
        raise HTTPException(
            status_code=409,
            detail="reservation_id already used",
        )

    result = await db.execute(
        update(Item)
        .where(Item.sku == sku, Item.stock >= payload.quantity)
        .values(stock=Item.stock - payload.quantity)
        .returning(Item)
    )
    item = result.scalar_one_or_none()

    if item is None:
        item_exists = await db.get(Item, sku)
        if item_exists is None:
            raise HTTPException(status_code=404, detail="item not found")
        raise HTTPException(status_code=409, detail="insufficient stock")

    db.add(
        Reservation(
            id=payload.reservation_id,
            sku=sku,
            quantity=payload.quantity,
        )
    )
    await db.commit()
    await db.refresh(item)
    return item


@app.post("/reservations/{reservation_id}/release")
async def release_reservation(
    reservation_id: str,
    db: AsyncSession = Depends(get_db),
):
    reservation = await db.get(Reservation, reservation_id)
    if reservation is None:
        return {"released": False}

    await db.execute(
        update(Item)
        .where(Item.sku == reservation.sku)
        .values(stock=Item.stock + reservation.quantity)
    )
    await db.delete(reservation)
    await db.commit()
    return {"released": True}
```

=== FILE: k8s/00-namespace.yaml ===
```yaml
apiVersion: v1
kind: Namespace
metadata:
  name: microservices
```

=== FILE: k8s/10-postgres-secret.yaml ===
```yaml
apiVersion: v1
kind: Secret
metadata:
  name: postgres-secret
  namespace: microservices
type: Opaque
stringData:
  POSTGRES_PASSWORD: postgres
  ORDERS_DB_PASSWORD: orders
  INVENTORY_DB_PASSWORD: inventory
```

=== FILE: k8s/20-postgres-init-configmap.yaml ===
```yaml
apiVersion: v1
kind: ConfigMap
metadata:
  name: postgres-init
  namespace: microservices
data:
  init-db.sh: |
    #!/bin/bash
    set -e
    psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" <<EOSQL
    CREATE USER orders WITH PASSWORD '${ORDERS_DB_PASSWORD}';
    CREATE DATABASE orders_db OWNER orders;
    CREATE USER inventory WITH PASSWORD '${INVENTORY_DB_PASSWORD}';
    CREATE DATABASE inventory_db OWNER inventory;
    EOSQL
```

=== FILE: k8s/30-postgres-statefulset.yaml ===
```yaml
apiVersion: apps/v1
kind: StatefulSet
metadata:
  name: postgres
  namespace: microservices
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
          ports:
            - containerPort: 5432
          env:
            - name: POSTGRES_DB
              value: postgres
            - name: POSTGRES_USER
              value: postgres
            - name: POSTGRES_PASSWORD
              valueFrom:
                secretKeyRef:
                  name: postgres-secret
                  key: POSTGRES_PASSWORD
            - name: ORDERS_DB_PASSWORD
              valueFrom:
                secretKeyRef:
                  name: postgres-secret
                  key: ORDERS_DB_PASSWORD
            - name: INVENTORY_DB_PASSWORD
              valueFrom:
                secretKeyRef:
                  name: postgres-secret
                  key: INVENTORY_DB_PASSWORD
          volumeMounts:
            - name: data
              mountPath: /var/lib/postgresql/data
            - name: init
              mountPath: /docker-entrypoint-initdb.d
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
              cpu: 500m
              memory: 512Mi
      volumes:
        - name: init
          configMap:
            name: postgres-init
            defaultMode: 0755
  volumeClaimTemplates:
    - metadata:
        name: data
      spec:
        accessModes:
          - ReadWriteOnce
        resources:
          requests:
            storage: 1Gi
```

=== FILE: k8s/40-postgres-service.yaml ===
```yaml
apiVersion: v1
kind: Service
metadata:
  name: postgres
  namespace: microservices
spec:
  clusterIP: None
  selector:
    app: postgres
  ports:
    - port: 5432
      targetPort: 5432
```

=== FILE: k8s/50-inventory-api-deployment.yaml ===
```yaml
apiVersion: apps/v1
kind: Deployment
metadata:
  name: inventory-api
  namespace: microservices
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
            - containerPort: 8000
          env:
            - name: INVENTORY_DB_PASSWORD
              valueFrom:
                secretKeyRef:
                  name: postgres-secret
                  key: INVENTORY_DB_PASSWORD
            - name: DATABASE_URL
              value: postgresql+asyncpg://inventory:$(INVENTORY_DB_PASSWORD)@postgres:5432/inventory_db
          readinessProbe:
            httpGet:
              path: /health
              port: 8000
            initialDelaySeconds: 5
            periodSeconds: 10
          livenessProbe:
            httpGet:
              path: /health
              port: 8000
            initialDelaySeconds: 15
            periodSeconds: 20
          resources:
            requests:
              cpu: 100m
              memory: 128Mi
            limits:
              cpu: 500m
              memory: 256Mi
```

=== FILE: k8s/60-inventory-api-service.yaml ===
```yaml
apiVersion: v1
kind: Service
metadata:
  name: inventory-api
  namespace: microservices
spec:
  selector:
    app: inventory-api
  ports:
    - port: 8000
      targetPort: 8000
```

=== FILE: k8s/70-orders-api-deployment.yaml ===
```yaml
apiVersion: apps/v1
kind: Deployment
metadata:
  name: orders-api
  namespace: microservices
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
            - name: ORDERS_DB_PASSWORD
              valueFrom:
                secretKeyRef:
                  name: postgres-secret
                  key: ORDERS_DB_PASSWORD
            - name: DATABASE_URL
              value: postgresql+asyncpg://orders:$(ORDERS_DB_PASSWORD)@postgres:5432/orders_db
            - name: INVENTORY_API_URL
              value: http://inventory-api:8000
          readinessProbe:
            httpGet:
              path: /health
              port: 8000
            initialDelaySeconds: 5
            periodSeconds: 10
          livenessProbe:
            httpGet:
              path: /health
              port: 8000
            initialDelaySeconds: 15
            periodSeconds: 20
          resources:
            requests:
              cpu: 100m
              memory: 128Mi
            limits:
              cpu: 500m
              memory: 256Mi
```

=== FILE: k8s/80-orders-api-service.yaml ===
```yaml
apiVersion: v1
kind: Service
metadata:
  name: orders-api
  namespace: microservices
spec:
  selector:
    app: orders-api
  ports:
    - port: 8000
      targetPort: 8000
```

=== FILE: k8s/90-ingress.yaml ===
```yaml
apiVersion: networking.k8s.io/v1
kind: Ingress
metadata:
  name: orders-api
  namespace: microservices
spec:
  ingressClassName: nginx
  rules:
    - host: orders.local
      http:
        paths:
          - path: /
            pathType: Prefix
            backend:
              service:
                name: orders-api
                port:
                  number: 8000
```