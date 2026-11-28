=== FILE: inventory-api/requirements.txt ===
```text
fastapi==0.115.6
uvicorn[standard]==0.32.1
sqlalchemy[asyncio]==2.0.36
asyncpg==0.30.0
pydantic==2.10.3
pydantic-settings==2.6.1
```

=== FILE: inventory-api/app/__init__.py ===
```python
```

=== FILE: inventory-api/app/db.py ===
```python
from collections.abc import AsyncGenerator
from pydantic_settings import BaseSettings
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase


class Settings(BaseSettings):
    database_url: str = "postgresql+asyncpg://postgres:postgres@localhost:5432/inventory_db"


settings = Settings()

engine = create_async_engine(settings.database_url, pool_pre_ping=True)
AsyncSessionLocal = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)


class Base(DeclarativeBase):
    pass


async def get_db() -> AsyncGenerator[AsyncSession, None]:
    async with AsyncSessionLocal() as session:
        yield session
```

=== FILE: inventory-api/app/models.py ===
```python
from sqlalchemy import CheckConstraint, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


class InventoryItem(Base):
    __tablename__ = "inventory_items"
    __table_args__ = (CheckConstraint("stock >= 0", name="ck_inventory_stock_non_negative"),)

    sku: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    stock: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
```

=== FILE: inventory-api/app/schemas.py ===
```python
from pydantic import BaseModel, ConfigDict, Field


class ItemCreate(BaseModel):
    sku: str = Field(..., min_length=1, max_length=64)
    name: str = Field(..., min_length=1, max_length=255)
    stock: int = Field(..., ge=0)


class ItemRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    sku: str
    name: str
    stock: int


class StockAdjustment(BaseModel):
    quantity: int = Field(..., gt=0)


class ReserveResponse(BaseModel):
    sku: str
    reserved_quantity: int
    remaining_stock: int
```

=== FILE: inventory-api/app/main.py ===
```python
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, HTTPException, status
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import Base, engine, get_db
from app.models import InventoryItem
from app.schemas import ItemCreate, ItemRead, ReserveResponse, StockAdjustment


@asynccontextmanager
async def lifespan(_: FastAPI):
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield
    await engine.dispose()


app = FastAPI(title="Inventory API", version="1.0.0", lifespan=lifespan)


@app.get("/health", status_code=status.HTTP_200_OK)
async def health(db: AsyncSession = Depends(get_db)) -> dict[str, str]:
    await db.execute(text("SELECT 1"))
    return {"status": "ok"}


@app.post("/items", response_model=ItemRead, status_code=status.HTTP_201_CREATED)
async def create_or_update_item(payload: ItemCreate, db: AsyncSession = Depends(get_db)) -> InventoryItem:
    item = await db.get(InventoryItem, payload.sku)
    if item is None:
        item = InventoryItem(sku=payload.sku, name=payload.name, stock=payload.stock)
        db.add(item)
    else:
        item.name = payload.name
        item.stock = payload.stock

    await db.commit()
    await db.refresh(item)
    return item


@app.get("/items/{sku}", response_model=ItemRead)
async def get_item(sku: str, db: AsyncSession = Depends(get_db)) -> InventoryItem:
    item = await db.get(InventoryItem, sku)
    if item is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"SKU '{sku}' not found")
    return item


@app.post("/items/{sku}/reserve", response_model=ReserveResponse)
async def reserve_stock(
    sku: str,
    payload: StockAdjustment,
    db: AsyncSession = Depends(get_db),
) -> ReserveResponse:
    stmt = select(InventoryItem).where(InventoryItem.sku == sku).with_for_update()
    result = await db.execute(stmt)
    item = result.scalar_one_or_none()

    if item is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"SKU '{sku}' not found")

    if item.stock < payload.quantity:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Insufficient stock for SKU '{sku}'. Available: {item.stock}, requested: {payload.quantity}",
        )

    item.stock -= payload.quantity
    await db.commit()
    await db.refresh(item)

    return ReserveResponse(sku=item.sku, reserved_quantity=payload.quantity, remaining_stock=item.stock)


@app.post("/items/{sku}/release", response_model=ItemRead)
async def release_stock(
    sku: str,
    payload: StockAdjustment,
    db: AsyncSession = Depends(get_db),
) -> InventoryItem:
    stmt = select(InventoryItem).where(InventoryItem.sku == sku).with_for_update()
    result = await db.execute(stmt)
    item = result.scalar_one_or_none()

    if item is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"SKU '{sku}' not found")

    item.stock += payload.quantity
    await db.commit()
    await db.refresh(item)
    return item
```

=== FILE: inventory-api/Dockerfile ===
```dockerfile
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

RUN addgroup --system app && adduser --system --ingroup app app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app

USER app

EXPOSE 8000

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
```

=== FILE: orders-api/requirements.txt ===
```text
fastapi==0.115.6
uvicorn[standard]==0.32.1
sqlalchemy[asyncio]==2.0.36
asyncpg==0.30.0
httpx==0.28.1
pydantic==2.10.3
pydantic-settings==2.6.1
```

=== FILE: orders-api/app/__init__.py ===
```python
```

=== FILE: orders-api/app/db.py ===
```python
from collections.abc import AsyncGenerator
from pydantic_settings import BaseSettings
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase


class Settings(BaseSettings):
    database_url: str = "postgresql+asyncpg://postgres:postgres@localhost:5432/orders_db"
    inventory_service_url: str = "http://localhost:8001"
    inventory_request_timeout: float = 5.0


settings = Settings()

engine = create_async_engine(settings.database_url, pool_pre_ping=True)
AsyncSessionLocal = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)


class Base(DeclarativeBase):
    pass


async def get_db() -> AsyncGenerator[AsyncSession, None]:
    async with AsyncSessionLocal() as session:
        yield session
```

=== FILE: orders-api/app/models.py ===
```python
from datetime import datetime, timezone
from sqlalchemy import DateTime, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


class Order(Base):
    __tablename__ = "orders"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    sku: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="CONFIRMED")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )
```

=== FILE: orders-api/app/schemas.py ===
```python
from datetime import datetime
from pydantic import BaseModel, ConfigDict, Field


class OrderCreate(BaseModel):
    sku: str = Field(..., min_length=1, max_length=64)
    quantity: int = Field(..., gt=0)


class OrderRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    sku: str
    quantity: int
    status: str
    created_at: datetime
```

=== FILE: orders-api/app/client.py ===
```python
import httpx
from fastapi import HTTPException, status

from app.db import settings


class InventoryClient:
    def __init__(self, base_url: str | None = None, timeout: float | None = None) -> None:
        self.base_url = (base_url or settings.inventory_service_url).rstrip("/")
        self.timeout = timeout or settings.inventory_request_timeout

    async def reserve_stock(self, sku: str, quantity: int) -> dict:
        url = f"{self.base_url}/items/{sku}/reserve"
        try:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                response = await client.post(url, json={"quantity": quantity})
        except httpx.RequestError as exc:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=f"Inventory service unreachable: {exc}",
            ) from exc

        if response.status_code == status.HTTP_200_OK:
            return response.json()

        if response.status_code in (status.HTTP_404_NOT_FOUND, status.HTTP_409_CONFLICT):
            detail = response.json().get("detail", "Inventory reservation failed")
            raise HTTPException(status_code=response.status_code, detail=detail)

        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Unexpected response from inventory service ({response.status_code})",
        )

    async def release_stock(self, sku: str, quantity: int) -> None:
        url = f"{self.base_url}/items/{sku}/release"
        try:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                await client.post(url, json={"quantity": quantity})
        except httpx.RequestError:
            # Best-effort compensation when DB persistence fails
            pass
```

=== FILE: orders-api/app/main.py ===
```python
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, HTTPException, status
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.client import InventoryClient
from app.db import Base, engine, get_db
from app.models import Order
from app.schemas import OrderCreate, OrderRead


@asynccontextmanager
async def lifespan(_: FastAPI):
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield
    await engine.dispose()


app = FastAPI(title="Orders API", version="1.0.0", lifespan=lifespan)
inventory_client = InventoryClient()


@app.get("/health", status_code=status.HTTP_200_OK)
async def health(db: AsyncSession = Depends(get_db)) -> dict[str, str]:
    await db.execute(text("SELECT 1"))
    return {"status": "ok"}


@app.post("/orders", response_model=OrderRead, status_code=status.HTTP_201_CREATED)
async def create_order(payload: OrderCreate, db: AsyncSession = Depends(get_db)) -> Order:
    await inventory_client.reserve_stock(sku=payload.sku, quantity=payload.quantity)

    order = Order(sku=payload.sku, quantity=payload.quantity, status="CONFIRMED")
    try:
        db.add(order)
        await db.commit()
        await db.refresh(order)
        return order
    except Exception as exc:
        await db.rollback()
        await inventory_client.release_stock(sku=payload.sku, quantity=payload.quantity)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to persist order",
        ) from exc


@app.get("/orders", response_model=list[OrderRead])
async def list_orders(db: AsyncSession = Depends(get_db)) -> list[Order]:
    result = await db.execute(select(Order).order_by(Order.id.desc()))
    return list(result.scalars().all())


@app.get("/orders/{order_id}", response_model=OrderRead)
async def get_order(order_id: int, db: AsyncSession = Depends(get_db)) -> Order:
    order = await db.get(Order, order_id)
    if order is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Order {order_id} not found")
    return order
```

=== FILE: orders-api/Dockerfile ===
```dockerfile
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

RUN addgroup --system app && adduser --system --ingroup app app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app

USER app

EXPOSE 8000

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
```

=== FILE: k8s/namespace.yaml ===
```yaml
apiVersion: v1
kind: Namespace
metadata:
  name: microservices
```

=== FILE: k8s/postgres-secret.yaml ===
```yaml
apiVersion: v1
kind: Secret
metadata:
  name: postgres-secret
  namespace: microservices
type: Opaque
stringData:
  POSTGRES_USER: postgres
  POSTGRES_PASSWORD: postgres-changeme
  INVENTORY_DATABASE_URL: postgresql+asyncpg://postgres:postgres-changeme@postgres:5432/inventory_db
  ORDERS_DATABASE_URL: postgresql+asyncpg://postgres:postgres-changeme@postgres:5432/orders_db
```

=== FILE: k8s/postgres.yaml ===
```yaml
apiVersion: v1
kind: ConfigMap
metadata:
  name: postgres-init-sql
  namespace: microservices
data:
  init.sql: |
    CREATE DATABASE inventory_db;
    CREATE DATABASE orders_db;
---
apiVersion: v1
kind: PersistentVolumeClaim
metadata:
  name: postgres-pvc
  namespace: microservices
spec:
  accessModes:
    - ReadWriteOnce
  resources:
    requests:
      storage: 1Gi
---
apiVersion: apps/v1
kind: Deployment
metadata:
  name: postgres
  namespace: microservices
  labels:
    app: postgres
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
              name: postgres
          envFrom:
            - secretRef:
                name: postgres-secret
          volumeMounts:
            - name: postgres-storage
              mountPath: /var/lib/postgresql/data
            - name: init-sql
              mountPath: /docker-entrypoint-initdb.d
          readinessProbe:
            exec:
              command: ["pg_isready", "-U", "postgres"]
            initialDelaySeconds: 5
            periodSeconds: 5
          livenessProbe:
            exec:
              command: ["pg_isready", "-U", "postgres"]
            initialDelaySeconds: 15
            periodSeconds: 10
      volumes:
        - name: postgres-storage
          persistentVolumeClaim:
            claimName: postgres-pvc
        - name: init-sql
          configMap:
            name: postgres-init-sql
---
apiVersion: v1
kind: Service
metadata:
  name: postgres
  namespace: microservices
spec:
  selector:
    app: postgres
  ports:
    - port: 5432
      targetPort: 5432
```

=== FILE: k8s/inventory-deployment.yaml ===
```yaml
apiVersion: apps/v1
kind: Deployment
metadata:
  name: inventory-api
  namespace: microservices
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
            - containerPort: 8000
          env:
            - name: DATABASE_URL
              valueFrom:
                secretKeyRef:
                  name: postgres-secret
                  key: INVENTORY_DATABASE_URL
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
---
apiVersion: v1
kind: Service
metadata:
  name: inventory-api
  namespace: microservices
spec:
  type: ClusterIP
  selector:
    app: inventory-api
  ports:
    - port: 8000
      targetPort: 8000
```

=== FILE: k8s/orders-deployment.yaml ===
```yaml
apiVersion: v1
kind: ConfigMap
metadata:
  name: orders-config
  namespace: microservices
data:
  INVENTORY_SERVICE_URL: "http://inventory-api:8000"
  INVENTORY_REQUEST_TIMEOUT: "5.0"
---
apiVersion: apps/v1
kind: Deployment
metadata:
  name: orders-api
  namespace: microservices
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
            - containerPort: 8000
          envFrom:
            - configMapRef:
                name: orders-config
          env:
            - name: DATABASE_URL
              valueFrom:
                secretKeyRef:
                  name: postgres-secret
                  key: ORDERS_DATABASE_URL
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
---
apiVersion: v1
kind: Service
metadata:
  name: orders-api
  namespace: microservices
spec:
  type: ClusterIP
  selector:
    app: orders-api
  ports:
    - port: 8000
      targetPort: 8000
```