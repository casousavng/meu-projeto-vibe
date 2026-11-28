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

=== FILE: inventory-api/app/config.py ===
```python
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    database_url: str = "postgresql+asyncpg://postgres:postgres@localhost:5432/inventory_db"
    service_name: str = "inventory-api"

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
        CheckConstraint("stock >= 0", name="ck_inventory_stock_non_negative"),
        CheckConstraint("unit_price >= 0", name="ck_inventory_price_non_negative"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    sku: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    unit_price: Mapped[Decimal] = mapped_column(Numeric(10, 2), nullable=False)
    stock: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )
```

=== FILE: inventory-api/app/schemas.py ===
```python
from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field


class ItemCreate(BaseModel):
    sku: str = Field(..., min_length=1, max_length=64)
    name: str = Field(..., min_length=1, max_length=255)
    unit_price: Decimal = Field(..., ge=0, decimal_places=2)
    stock: int = Field(..., ge=0)


class ItemResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    sku: str
    name: str
    unit_price: Decimal
    stock: int
    created_at: datetime
    updated_at: datetime


class StockAdjustmentRequest(BaseModel):
    quantity: int = Field(..., gt=0)


class StockReservationResponse(BaseModel):
    sku: str
    reserved_quantity: int
    remaining_stock: int
    unit_price: Decimal
```

=== FILE: inventory-api/app/main.py ===
```python
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, HTTPException, status
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.database import Base, engine, get_db
from app.models import InventoryItem
from app.schemas import (
    ItemCreate,
    ItemResponse,
    StockAdjustmentRequest,
    StockReservationResponse,
)


@asynccontextmanager
async def lifespan(_: FastAPI):
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield
    await engine.dispose()


app = FastAPI(title=settings.service_name, lifespan=lifespan)


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok", "service": settings.service_name}


@app.get("/ready")
async def ready(db: AsyncSession = Depends(get_db)) -> dict[str, str]:
    await db.execute(text("SELECT 1"))
    return {"status": "ready"}


@app.post("/items", response_model=ItemResponse, status_code=status.HTTP_201_CREATED)
async def create_or_update_item(
    payload: ItemCreate, db: AsyncSession = Depends(get_db)
) -> InventoryItem:
    result = await db.execute(select(InventoryItem).where(InventoryItem.sku == payload.sku))
    item = result.scalar_one_or_none()

    if item is None:
        item = InventoryItem(
            sku=payload.sku,
            name=payload.name,
            unit_price=payload.unit_price,
            stock=payload.stock,
        )
        db.add(item)
    else:
        item.name = payload.name
        item.unit_price = payload.unit_price
        item.stock = payload.stock

    await db.commit()
    await db.refresh(item)
    return item


@app.get("/items", response_model=list[ItemResponse])
async def list_items(db: AsyncSession = Depends(get_db)) -> list[InventoryItem]:
    result = await db.execute(select(InventoryItem).order_by(InventoryItem.id))
    return list(result.scalars().all())


@app.get("/items/{sku}", response_model=ItemResponse)
async def get_item(sku: str, db: AsyncSession = Depends(get_db)) -> InventoryItem:
    result = await db.execute(select(InventoryItem).where(InventoryItem.sku == sku))
    item = result.scalar_one_or_none()
    if item is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Item not found")
    return item


@app.post("/items/{sku}/reserve", response_model=StockReservationResponse)
async def reserve_stock(
    sku: str, payload: StockAdjustmentRequest, db: AsyncSession = Depends(get_db)
) -> StockReservationResponse:
    result = await db.execute(
        select(InventoryItem).where(InventoryItem.sku == sku).with_for_update()
    )
    item = result.scalar_one_or_none()

    if item is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Item not found")

    if item.stock < payload.quantity:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Insufficient stock for SKU '{sku}'. Available: {item.stock}",
        )

    item.stock -= payload.quantity
    await db.commit()
    await db.refresh(item)

    return StockReservationResponse(
        sku=item.sku,
        reserved_quantity=payload.quantity,
        remaining_stock=item.stock,
        unit_price=item.unit_price,
    )


@app.post("/items/{sku}/release", response_model=ItemResponse)
async def release_stock(
    sku: str, payload: StockAdjustmentRequest, db: AsyncSession = Depends(get_db)
) -> InventoryItem:
    result = await db.execute(
        select(InventoryItem).where(InventoryItem.sku == sku).with_for_update()
    )
    item = result.scalar_one_or_none()

    if item is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Item not found")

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

RUN addgroup --system appgroup && adduser --system --ingroup appgroup appuser

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app

USER appuser

EXPOSE 8000

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
```

=== FILE: orders-api/requirements.txt ===
```text
fastapi==0.115.6
uvicorn[standard]==0.32.1
sqlalchemy[asyncio]==2.0.36
asyncpg==0.30.0
pydantic==2.10.3
pydantic-settings==2.6.1
httpx==0.28.1
```

=== FILE: orders-api/app/__init__.py ===
```python
```

=== FILE: orders-api/app/config.py ===
```python
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    database_url: str = "postgresql+asyncpg://postgres:postgres@localhost:5432/orders_db"
    inventory_api_url: str = "http://localhost:8001"
    request_timeout_seconds: float = 5.0
    service_name: str = "orders-api"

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
from datetime import datetime
from decimal import Decimal

from sqlalchemy import DateTime, Integer, Numeric, String, func
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class Order(Base):
    __tablename__ = "orders"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    sku: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    unit_price: Mapped[Decimal] = mapped_column(Numeric(10, 2), nullable=False)
    total_price: Mapped[Decimal] = mapped_column(Numeric(10, 2), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="CONFIRMED")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
```

=== FILE: orders-api/app/schemas.py ===
```python
from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field


class OrderCreate(BaseModel):
    sku: str = Field(..., min_length=1, max_length=64)
    quantity: int = Field(..., gt=0)


class OrderResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    sku: str
    quantity: int
    unit_price: Decimal
    total_price: Decimal
    status: str
    created_at: datetime
```

=== FILE: orders-api/app/main.py ===
```python
from contextlib import asynccontextmanager
from decimal import Decimal

import httpx
from fastapi import Depends, FastAPI, HTTPException, Request, status
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.database import Base, engine, get_db
from app.models import Order
from app.schemas import OrderCreate, OrderResponse


@asynccontextmanager
async def lifespan(app_instance: FastAPI):
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    app_instance.state.http_client = httpx.AsyncClient(
        base_url=settings.inventory_api_url,
        timeout=settings.request_timeout_seconds,
    )
    yield
    await app_instance.state.http_client.aclose()
    await engine.dispose()


app = FastAPI(title=settings.service_name, lifespan=lifespan)


def get_http_client(request: Request) -> httpx.AsyncClient:
    return request.app.state.http_client


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok", "service": settings.service_name}


@app.get("/ready")
async def ready(db: AsyncSession = Depends(get_db)) -> dict[str, str]:
    await db.execute(text("SELECT 1"))
    return {"status": "ready"}


@app.post("/orders", response_model=OrderResponse, status_code=status.HTTP_201_CREATED)
async def create_order(
    payload: OrderCreate,
    db: AsyncSession = Depends(get_db),
    client: httpx.AsyncClient = Depends(get_http_client),
) -> Order:
    try:
        response = await client.post(
            f"/items/{payload.sku}/reserve",
            json={"quantity": payload.quantity},
        )
    except httpx.RequestError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"Inventory service unreachable: {exc}",
        ) from exc

    if response.status_code == status.HTTP_404_NOT_FOUND:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="SKU not found")
    if response.status_code == status.HTTP_409_CONFLICT:
        detail = response.json().get("detail", "Insufficient inventory")
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=detail)
    if response.is_error:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Failed to reserve inventory",
        )

    reservation = response.json()
    unit_price = Decimal(str(reservation["unit_price"]))
    total_price = (unit_price * payload.quantity).quantize(Decimal("0.01"))

    order = Order(
        sku=payload.sku,
        quantity=payload.quantity,
        unit_price=unit_price,
        total_price=total_price,
        status="CONFIRMED",
    )
    db.add(order)

    try:
        await db.commit()
        await db.refresh(order)
    except Exception as exc:
        await db.rollback()
        # Best-effort compensation if persisting the order fails
        try:
            await client.post(
                f"/items/{payload.sku}/release",
                json={"quantity": payload.quantity},
            )
        except httpx.RequestError:
            pass
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to persist order",
        ) from exc

    return order


@app.get("/orders", response_model=list[OrderResponse])
async def list_orders(db: AsyncSession = Depends(get_db)) -> list[Order]:
    result = await db.execute(select(Order).order_by(Order.id.desc()))
    return list(result.scalars().all())


@app.get("/orders/{order_id}", response_model=OrderResponse)
async def get_order(order_id: int, db: AsyncSession = Depends(get_db)) -> Order:
    result = await db.execute(select(Order).where(Order.id == order_id))
    order = result.scalar_one_or_none()
    if order is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Order not found")
    return order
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

=== FILE: k8s/namespace.yaml ===
```yaml
apiVersion: v1
kind: Namespace
metadata:
  name: shop
```

=== FILE: k8s/postgres-secret.yaml ===
```yaml
apiVersion: v1
kind: Secret
metadata:
  name: postgres-secret
  namespace: shop
type: Opaque
stringData:
  POSTGRES_USER: postgres
  POSTGRES_PASSWORD: supersecretpassword
  INVENTORY_DATABASE_URL: postgresql+asyncpg://postgres:supersecretpassword@postgres:5432/inventory_db
  ORDERS_DATABASE_URL: postgresql+asyncpg://postgres:supersecretpassword@postgres:5432/orders_db
```

=== FILE: k8s/postgres-init-configmap.yaml ===
```yaml
apiVersion: v1
kind: ConfigMap
metadata:
  name: postgres-init-sql
  namespace: shop
data:
  init.sql: |
    CREATE DATABASE inventory_db;
    CREATE DATABASE orders_db;
```

=== FILE: k8s/postgres.yaml ===
```yaml
apiVersion: v1
kind: Service
metadata:
  name: postgres
  namespace: shop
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
            - name: PGDATA
              value: /var/lib/postgresql/data/pgdata
            - name: POSTGRES_DB
              value: postgres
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
        - name: init-sql
          configMap:
            name: postgres-init-sql
  volumeClaimTemplates:
    - metadata:
        name: postgres-storage
      spec:
        accessModes: ["ReadWriteOnce"]
        resources:
          requests:
            storage: 5Gi
```

=== FILE: k8s/inventory-api.yaml ===
```yaml
apiVersion: v1
kind: ConfigMap
metadata:
  name: inventory-api-config
  namespace: shop
data:
  SERVICE_NAME: inventory-api
---
apiVersion: apps/v1
kind: Deployment
metadata:
  name: inventory-api
  namespace: shop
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
          envFrom:
            - configMapRef:
                name: inventory-api-config
          readinessProbe:
            httpGet:
              path: /ready
              port: 8000
            initialDelaySeconds: 5
            periodSeconds: 5
          livenessProbe:
            httpGet:
              path: /health
              port: 8000
            initialDelaySeconds: 10
            periodSeconds: 10
          resources:
            requests:
              cpu: 100m
              memory: 128Mi
            limits:
              cpu: 500m
              memory: 512Mi
---
apiVersion: v1
kind: Service
metadata:
  name: inventory-api
  namespace: shop
spec:
  selector:
    app: inventory-api
  ports:
    - name: http
      port: 8000
      targetPort: 8000
  type: ClusterIP
```

=== FILE: k8s/orders-api.yaml ===
```yaml
apiVersion: v1
kind: ConfigMap
metadata:
  name: orders-api-config
  namespace: shop
data:
  SERVICE_NAME: orders-api
  INVENTORY_API_URL: http://inventory-api:8000
  REQUEST_TIMEOUT_SECONDS: "5.0"
---
apiVersion: apps/v1
kind: Deployment
metadata:
  name: orders-api
  namespace: shop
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
              valueFrom:
                secretKeyRef:
                  name: postgres-secret
                  key: ORDERS_DATABASE_URL
          envFrom:
            - configMapRef:
                name: orders-api-config
          readinessProbe:
            httpGet:
              path: /ready
              port: 8000
            initialDelaySeconds: 5
            periodSeconds: 5
          livenessProbe:
            httpGet:
              path: /health
              port: 8000
            initialDelaySeconds: 10
            periodSeconds: 10
          resources:
            requests:
              cpu: 100m
              memory: 128Mi
            limits:
              cpu: 500m
              memory: 512Mi
---
apiVersion: v1
kind: Service
metadata:
  name: orders-api
  namespace: shop
spec:
  selector:
    app: orders-api
  ports:
    - name: http
      port: 8000
      targetPort: 8000
  type: ClusterIP
```