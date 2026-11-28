=== FILE: inventory-api/requirements.txt ===
```text
fastapi==0.115.6
uvicorn[standard]==0.34.0
sqlalchemy==2.0.36
asyncpg==0.30.0
greenlet==3.1.1
pydantic-settings==2.7.0
```

=== FILE: inventory-api/Dockerfile ===
```dockerfile
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

RUN addgroup --system appgroup && adduser --system --ingroup appgroup appuser

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app

USER appuser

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
    app_name: str = "inventory-api"
    database_url: str = "postgresql+asyncpg://postgres:postgres@localhost:5432/inventory"

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")


settings = Settings()
```

=== FILE: inventory-api/app/database.py ===
```python
from collections.abc import AsyncGenerator

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase

from app.config import settings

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
from datetime import datetime
from decimal import Decimal

from sqlalchemy import CheckConstraint, DateTime, Integer, Numeric, String, func
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class InventoryItem(Base):
    __tablename__ = "inventory_items"
    __table_args__ = (
        CheckConstraint("quantity >= 0", name="ck_inventory_quantity_non_negative"),
    )

    sku: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    quantity: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    unit_price: Mapped[Decimal] = mapped_column(Numeric(10, 2), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )
```

=== FILE: inventory-api/app/schemas.py ===
```python
from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field


class ItemCreate(BaseModel):
    sku: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=255)
    quantity: int = Field(ge=0)
    unit_price: Decimal = Field(gt=0, max_digits=10, decimal_places=2)


class ItemResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    sku: str
    name: str
    quantity: int
    unit_price: Decimal
    updated_at: datetime


class StockAdjustmentRequest(BaseModel):
    quantity: int = Field(gt=0)


class ReserveResponse(BaseModel):
    sku: str
    reserved_quantity: int
    remaining_quantity: int
    unit_price: Decimal
```

=== FILE: inventory-api/app/main.py ===
```python
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, HTTPException, status
from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.database import Base, engine, get_db
from app.models import InventoryItem
from app.schemas import ItemCreate, ItemResponse, ReserveResponse, StockAdjustmentRequest


@asynccontextmanager
async def lifespan(_: FastAPI):
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield
    await engine.dispose()


app = FastAPI(title=settings.app_name, lifespan=lifespan)


@app.get("/healthz")
async def healthz(db: AsyncSession = Depends(get_db)) -> dict[str, str]:
    await db.execute(text("SELECT 1"))
    return {"status": "ok"}


@app.post("/items", response_model=ItemResponse, status_code=status.HTTP_201_CREATED)
async def create_or_update_item(
    payload: ItemCreate,
    db: AsyncSession = Depends(get_db),
) -> InventoryItem:
    item = await db.get(InventoryItem, payload.sku)
    if item is None:
        item = InventoryItem(
            sku=payload.sku,
            name=payload.name,
            quantity=payload.quantity,
            unit_price=payload.unit_price,
        )
        db.add(item)
    else:
        item.name = payload.name
        item.quantity = payload.quantity
        item.unit_price = payload.unit_price

    await db.commit()
    await db.refresh(item)
    return item


@app.get("/items", response_model=list[ItemResponse])
async def list_items(db: AsyncSession = Depends(get_db)) -> list[InventoryItem]:
    result = await db.execute(select(InventoryItem).order_by(InventoryItem.sku))
    return list(result.scalars().all())


@app.get("/items/{sku}", response_model=ItemResponse)
async def get_item(sku: str, db: AsyncSession = Depends(get_db)) -> InventoryItem:
    item = await db.get(InventoryItem, sku)
    if item is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Item not found")
    return item


@app.post("/items/{sku}/reserve", response_model=ReserveResponse)
async def reserve_stock(
    sku: str,
    payload: StockAdjustmentRequest,
    db: AsyncSession = Depends(get_db),
) -> ReserveResponse:
    stmt = (
        update(InventoryItem)
        .where(InventoryItem.sku == sku, InventoryItem.quantity >= payload.quantity)
        .values(quantity=InventoryItem.quantity - payload.quantity)
        .returning(InventoryItem)
    )
    result = await db.execute(stmt)
    item = result.scalar_one_or_none()

    if item is None:
        await db.rollback()
        existing = await db.get(InventoryItem, sku)
        if existing is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Item not found")
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Insufficient stock for SKU '{sku}'",
        )

    await db.commit()
    return ReserveResponse(
        sku=item.sku,
        reserved_quantity=payload.quantity,
        remaining_quantity=item.quantity,
        unit_price=item.unit_price,
    )


@app.post("/items/{sku}/release", response_model=ItemResponse)
async def release_stock(
    sku: str,
    payload: StockAdjustmentRequest,
    db: AsyncSession = Depends(get_db),
) -> InventoryItem:
    stmt = (
        update(InventoryItem)
        .where(InventoryItem.sku == sku)
        .values(quantity=InventoryItem.quantity + payload.quantity)
        .returning(InventoryItem)
    )
    result = await db.execute(stmt)
    item = result.scalar_one_or_none()
    if item is None:
        await db.rollback()
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Item not found")

    await db.commit()
    await db.refresh(item)
    return item
```

=== FILE: orders-api/requirements.txt ===
```text
fastapi==0.115.6
uvicorn[standard]==0.34.0
sqlalchemy==2.0.36
asyncpg==0.30.0
greenlet==3.1.1
pydantic-settings==2.7.0
httpx==0.28.1
```

=== FILE: orders-api/Dockerfile ===
```dockerfile
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

RUN addgroup --system appgroup && adduser --system --ingroup appgroup appuser

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app

USER appuser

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
    app_name: str = "orders-api"
    database_url: str = "postgresql+asyncpg://postgres:postgres@localhost:5432/orders"
    inventory_api_url: str = "http://inventory-api:8000"
    http_timeout_seconds: float = 5.0

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")


settings = Settings()
```

=== FILE: orders-api/app/database.py ===
```python
from collections.abc import AsyncGenerator

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase

from app.config import settings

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
import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import DateTime, Integer, Numeric, String, Uuid, func
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class Order(Base):
    __tablename__ = "orders"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    sku: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    total_price: Mapped[Decimal] = mapped_column(Numeric(10, 2), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="CONFIRMED")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )
```

=== FILE: orders-api/app/schemas.py ===
```python
import uuid
from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field


class OrderCreate(BaseModel):
    sku: str = Field(min_length=1, max_length=64)
    quantity: int = Field(gt=0)


class OrderResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    sku: str
    quantity: int
    total_price: Decimal
    status: str
    created_at: datetime
```

=== FILE: orders-api/app/inventory_client.py ===
```python
from decimal import Decimal

import httpx
from fastapi import HTTPException, status

from app.config import settings


class InventoryClient:
    def __init__(self, base_url: str, timeout: float) -> None:
        self._client = httpx.AsyncClient(base_url=base_url.rstrip("/"), timeout=timeout)

    async def close(self) -> None:
        await self._client.aclose()

    async def reserve_stock(self, sku: str, quantity: int) -> Decimal:
        try:
            response = await self._client.post(
                f"/items/{sku}/reserve",
                json={"quantity": quantity},
            )
        except httpx.RequestError as exc:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=f"Inventory service unavailable: {exc}",
            ) from exc

        if response.status_code == status.HTTP_404_NOT_FOUND:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"SKU '{sku}' not found in inventory",
            )
        if response.status_code == status.HTTP_409_CONFLICT:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=response.json().get("detail", "Insufficient inventory"),
            )
        if response.status_code >= 400:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail="Unexpected error from inventory service",
            )

        data = response.json()
        return Decimal(str(data["unit_price"]))

    async def release_stock(self, sku: str, quantity: int) -> None:
        try:
            await self._client.post(
                f"/items/{sku}/release",
                json={"quantity": quantity},
            )
        except httpx.RequestError:
            pass


inventory_client = InventoryClient(
    base_url=settings.inventory_api_url,
    timeout=settings.http_timeout_seconds,
)
```

=== FILE: orders-api/app/main.py ===
```python
import uuid
from contextlib import asynccontextmanager
from decimal import Decimal

from fastapi import Depends, FastAPI, HTTPException, status
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.database import Base, engine, get_db
from app.inventory_client import inventory_client
from app.models import Order
from app.schemas import OrderCreate, OrderResponse


@asynccontextmanager
async def lifespan(_: FastAPI):
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield
    await inventory_client.close()
    await engine.dispose()


app = FastAPI(title=settings.app_name, lifespan=lifespan)


@app.get("/healthz")
async def healthz(db: AsyncSession = Depends(get_db)) -> dict[str, str]:
    await db.execute(text("SELECT 1"))
    return {"status": "ok"}


@app.post("/orders", response_model=OrderResponse, status_code=status.HTTP_201_CREATED)
async def create_order(
    payload: OrderCreate,
    db: AsyncSession = Depends(get_db),
) -> Order:
    unit_price = await inventory_client.reserve_stock(payload.sku, payload.quantity)
    total_price = (unit_price * payload.quantity).quantize(Decimal("0.01"))

    order = Order(
        sku=payload.sku,
        quantity=payload.quantity,
        total_price=total_price,
        status="CONFIRMED",
    )
    db.add(order)

    try:
        await db.commit()
        await db.refresh(order)
    except Exception as exc:
        await db.rollback()
        await inventory_client.release_stock(payload.sku, payload.quantity)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to persist order",
        ) from exc

    return order


@app.get("/orders", response_model=list[OrderResponse])
async def list_orders(db: AsyncSession = Depends(get_db)) -> list[Order]:
    result = await db.execute(select(Order).order_by(Order.created_at.desc()))
    return list(result.scalars().all())


@app.get("/orders/{order_id}", response_model=OrderResponse)
async def get_order(order_id: uuid.UUID, db: AsyncSession = Depends(get_db)) -> Order:
    order = await db.get(Order, order_id)
    if order is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Order not found")
    return order
```

=== FILE: k8s/namespace.yaml ===
```yaml
apiVersion: v1
kind: Namespace
metadata:
  name: microservices
```

=== FILE: k8s/postgres.yaml ===
```yaml
apiVersion: v1
kind: Secret
metadata:
  name: postgres-secret
  namespace: microservices
type: Opaque
stringData:
  POSTGRES_USER: appuser
  POSTGRES_PASSWORD: changeme
  POSTGRES_DB: postgres
---
apiVersion: v1
kind: ConfigMap
metadata:
  name: postgres-init-sql
  namespace: microservices
data:
  init-databases.sql: |
    CREATE DATABASE inventory;
    CREATE DATABASE orders;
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
spec:
  replicas: 1
  selector:
    matchLabels:
      app: postgres
  strategy:
    type: Recreate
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
            - name: postgres-storage
              mountPath: /var/lib/postgresql/data
            - name: init-sql
              mountPath: /docker-entrypoint-initdb.d
          readinessProbe:
            exec:
              command: ["pg_isready", "-U", "appuser"]
            initialDelaySeconds: 5
            periodSeconds: 5
          livenessProbe:
            exec:
              command: ["pg_isready", "-U", "appuser"]
            initialDelaySeconds: 15
            periodSeconds: 10
          resources:
            requests:
              cpu: 100m
              memory: 256Mi
            limits:
              cpu: 500m
              memory: 512Mi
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

=== FILE: k8s/inventory-api.yaml ===
```yaml
apiVersion: v1
kind: Secret
metadata:
  name: inventory-api-secret
  namespace: microservices
type: Opaque
stringData:
  DATABASE_URL: postgresql+asyncpg://appuser:changeme@postgres:5432/inventory
---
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
          envFrom:
            - secretRef:
                name: inventory-api-secret
          readinessProbe:
            httpGet:
              path: /healthz
              port: 8000
            initialDelaySeconds: 5
            periodSeconds: 5
          livenessProbe:
            httpGet:
              path: /healthz
              port: 8000
            initialDelaySeconds: 15
            periodSeconds: 10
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
  selector:
    app: inventory-api
  ports:
    - port: 8000
      targetPort: 8000
```

=== FILE: k8s/orders-api.yaml ===
```yaml
apiVersion: v1
kind: ConfigMap
metadata:
  name: orders-api-config
  namespace: microservices
data:
  INVENTORY_API_URL: http://inventory-api:8000
  HTTP_TIMEOUT_SECONDS: "5.0"
---
apiVersion: v1
kind: Secret
metadata:
  name: orders-api-secret
  namespace: microservices
type: Opaque
stringData:
  DATABASE_URL: postgresql+asyncpg://appuser:changeme@postgres:5432/orders
---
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
          envFrom:
            - configMapRef:
                name: orders-api-config
            - secretRef:
                name: orders-api-secret
          readinessProbe:
            httpGet:
              path: /healthz
              port: 8000
            initialDelaySeconds: 5
            periodSeconds: 5
          livenessProbe:
            httpGet:
              path: /healthz
              port: 8000
            initialDelaySeconds: 15
            periodSeconds: 10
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
  selector:
    app: orders-api
  ports:
    - port: 8000
      targetPort: 8000
```