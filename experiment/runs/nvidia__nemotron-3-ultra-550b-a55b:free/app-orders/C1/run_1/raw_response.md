=== FILE: orders-api/requirements.txt ===
```text
fastapi==0.109.0
uvicorn[standard]==0.27.0
sqlalchemy==2.0.25
asyncpg==0.29.0
pydantic==2.5.3
pydantic-settings==2.1.0
httpx==0.26.0
python-dotenv==1.0.0
```

=== FILE: orders-api/Dockerfile ===
```dockerfile
FROM python:3.12-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY ./app ./app

EXPOSE 8000

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
```

=== FILE: orders-api/app/__init__.py ===
```python
# Empty init to make app a package
```

=== FILE: orders-api/app/config.py ===
```python
from pydantic_settings import BaseSettings
from functools import lru_cache

class Settings(BaseSettings):
    DATABASE_URL: str = "postgresql+asyncpg://postgres:postgres@postgres:5432/orders"
    INVENTORY_API_URL: str = "http://inventory-api:8000"

    class Config:
        env_file = ".env"

@lru_cache()
def get_settings() -> Settings:
    return Settings()
```

=== FILE: orders-api/app/database.py ===
```python
from sqlalchemy.ext.asyncio import create_async_engine, AsyncSession, async_sessionmaker
from sqlalchemy.orm import declarative_base
from .config import get_settings

settings = get_settings()

engine = create_async_engine(settings.DATABASE_URL, echo=True, future=True)
AsyncSessionLocal = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

Base = declarative_base()

async def get_db() -> AsyncSession:
    async with AsyncSessionLocal() as session:
        yield session

async def init_db():
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
```

=== FILE: orders-api/app/models.py ===
```python
from sqlalchemy import Column, Integer, String, DateTime, ForeignKey, Enum as SQLEnum, Numeric
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func
from .database import Base
import enum

class OrderStatus(str, enum.Enum):
    PENDING = "PENDING"
    CONFIRMED = "CONFIRMED"
    CANCELLED = "CANCELLED"

class Order(Base):
    __tablename__ = "orders"

    id = Column(Integer, primary_key=True, index=True)
    customer_name = Column(String, nullable=False)
    product_id = Column(Integer, nullable=False)
    quantity = Column(Integer, nullable=False)
    total_price = Column(Numeric(10, 2), nullable=False)
    status = Column(SQLEnum(OrderStatus), default=OrderStatus.PENDING, nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())

    def __repr__(self):
        return f"<Order(id={self.id}, customer='{self.customer_name}', product_id={self.product_id}, qty={self.quantity})>"
```

=== FILE: orders-api/app/schemas.py ===
```python
from pydantic import BaseModel, Field
from typing import Optional
from datetime import datetime
from .models import OrderStatus

class OrderCreate(BaseModel):
    customer_name: str = Field(..., min_length=1, max_length=100)
    product_id: int = Field(..., gt=0)
    quantity: int = Field(..., gt=0)

class OrderRead(OrderCreate):
    id: int
    total_price: float
    status: OrderStatus
    created_at: datetime
    updated_at: Optional[datetime] = None

    class Config:
        from_attributes = True

class InventoryCheck(BaseModel):
    product_id: int
    quantity: int
    available: bool
    price_per_unit: Optional[float] = None
```

=== FILE: orders-api/app/crud.py ===
```python
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from .models import Order, OrderStatus
from .schemas import OrderCreate
from typing import List, Optional

async def create_order(db: AsyncSession, order_in: OrderCreate, total_price: float) -> Order:
    order = Order(
        customer_name=order_in.customer_name,
        product_id=order_in.product_id,
        quantity=order_in.quantity,
        total_price=total_price,
        status=OrderStatus.PENDING
    )
    db.add(order)
    await db.commit()
    await db.refresh(order)
    return order

async def get_order(db: AsyncSession, order_id: int) -> Optional[Order]:
    result = await db.execute(select(Order).where(Order.id == order_id))
    return result.scalar_one_or_none()

async def get_orders(db: AsyncSession, skip: int = 0, limit: int = 100) -> List[Order]:
    result = await db.execute(select(Order).offset(skip).limit(limit))
    return result.scalars().all()

async def update_order_status(db: AsyncSession, order_id: int, status: OrderStatus) -> Optional[Order]:
    order = await get_order(db, order_id)
    if order:
        order.status = status
        await db.commit()
        await db.refresh(order)
    return order
```

=== FILE: orders-api/app/main.py ===
```python
from fastapi import FastAPI, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession
from typing import List
import httpx

from .database import get_db, init_db
from .models import OrderStatus
from .schemas import OrderCreate, OrderRead, InventoryCheck
from .crud import create_order, get_order, get_orders, update_order_status
from .config import get_settings

settings = get_settings()

app = FastAPI(title="Orders API", version="1.0.0")

@app.on_event("startup")
async def startup():
    await init_db()

@app.post("/orders/", response_model=OrderRead, status_code=status.HTTP_201_CREATED)
async def create_new_order(order_in: OrderCreate, db: AsyncSession = Depends(get_db)):
    # Check inventory via inventory-api
    async with httpx.AsyncClient() as client:
        try:
            resp = await client.post(
                f"{settings.INVENTORY_API_URL}/inventory/check",
                json={"product_id": order_in.product_id, "quantity": order_in.quantity},
                timeout=5.0
            )
            resp.raise_for_status()
            inventory_data = InventoryCheck(**resp.json())
        except httpx.HTTPStatusError as e:
            raise HTTPException(status_code=502, detail=f"Inventory service error: {e.response.text}")
        except httpx.RequestError as e:
            raise HTTPException(status_code=503, detail=f"Inventory service unavailable: {str(e)}")

    if not inventory_data.available:
        raise HTTPException(status_code=400, detail="Insufficient inventory")

    if inventory_data.price_per_unit is None:
        raise HTTPException(status_code=500, detail="Inventory service did not return price")

    total_price = inventory_data.price_per_unit * order_in.quantity

    # Reserve inventory (decrease stock)
    async with httpx.AsyncClient() as client:
        try:
            reserve_resp = await client.post(
                f"{settings.INVENTORY_API_URL}/inventory/reserve",
                json={"product_id": order_in.product_id, "quantity": order_in.quantity},
                timeout=5.0
            )
            reserve_resp.raise_for_status()
        except httpx.HTTPStatusError as e:
            raise HTTPException(status_code=502, detail=f"Failed to reserve inventory: {e.response.text}")
        except httpx.RequestError as e:
            raise HTTPException(status_code=503, detail=f"Inventory service unavailable during reserve: {str(e)}")

    # Create order in DB
    order = await create_order(db, order_in, total_price)
    return order

@app.get("/orders/{order_id}", response_model=OrderRead)
async def read_order(order_id: int, db: AsyncSession = Depends(get_db)):
    order = await get_order(db, order_id)
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")
    return order

@app.get("/orders/", response_model=List[OrderRead])
async def list_orders(skip: int = 0, limit: int = 100, db: AsyncSession = Depends(get_db)):
    orders = await get_orders(db, skip=skip, limit=limit)
    return orders

@app.patch("/orders/{order_id}/cancel", response_model=OrderRead)
async def cancel_order(order_id: int, db: AsyncSession = Depends(get_db)):
    order = await get_order(db, order_id)
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")
    if order.status == OrderStatus.CANCELLED:
        raise HTTPException(status_code=400, detail="Order already cancelled")
    if order.status == OrderStatus.CONFIRMED:
        # Release inventory back
        async with httpx.AsyncClient() as client:
            try:
                await client.post(
                    f"{settings.INVENTORY_API_URL}/inventory/release",
                    json={"product_id": order.product_id, "quantity": order.quantity},
                    timeout=5.0
                )
            except httpx.HTTPError:
                # Log error but continue with cancellation
                pass
    order = await update_order_status(db, order_id, OrderStatus.CANCELLED)
    return order

@app.patch("/orders/{order_id}/confirm", response_model=OrderRead)
async def confirm_order(order_id: int, db: AsyncSession = Depends(get_db)):
    order = await get_order(db, order_id)
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")
    if order.status != OrderStatus.PENDING:
        raise HTTPException(status_code=400, detail="Only pending orders can be confirmed")
    order = await update_order_status(db, order_id, OrderStatus.CONFIRMED)
    return order

@app.get("/health")
async def health_check():
    return {"status": "ok"}
```

=== FILE: inventory-api/requirements.txt ===
```text
fastapi==0.109.0
uvicorn[standard]==0.27.0
sqlalchemy==2.0.25
asyncpg==0.29.0
pydantic==2.5.3
pydantic-settings==2.1.0
python-dotenv==1.0.0
```

=== FILE: inventory-api/Dockerfile ===
```dockerfile
FROM python:3.12-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY ./app ./app

EXPOSE 8000

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
```

=== FILE: inventory-api/app/__init__.py ===
```python
# Empty init to make app a package
```

=== FILE: inventory-api/app/config.py ===
```python
from pydantic_settings import BaseSettings
from functools import lru_cache

class Settings(BaseSettings):
    DATABASE_URL: str = "postgresql+asyncpg://postgres:postgres@postgres:5432/inventory"

    class Config:
        env_file = ".env"

@lru_cache()
def get_settings() -> Settings:
    return Settings()
```

=== FILE: inventory-api/app/database.py ===
```python
from sqlalchemy.ext.asyncio import create_async_engine, AsyncSession, async_sessionmaker
from sqlalchemy.orm import declarative_base
from .config import get_settings

settings = get_settings()

engine = create_async_engine(settings.DATABASE_URL, echo=True, future=True)
AsyncSessionLocal = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

Base = declarative_base()

async def get_db() -> AsyncSession:
    async with AsyncSessionLocal() as session:
        yield session

async def init_db():
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
```

=== FILE: inventory-api/app/models.py ===
```python
from sqlalchemy import Column, Integer, String, Numeric, DateTime
from sqlalchemy.sql import func
from .database import Base

class Product(Base):
    __tablename__ = "products"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String, nullable=False)
    description = Column(String, nullable=True)
    price = Column(Numeric(10, 2), nullable=False)
    stock_quantity = Column(Integer, default=0, nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())

    def __repr__(self):
        return f"<Product(id={self.id}, name='{self.name}', stock={self.stock_quantity})>"
```

=== FILE: inventory-api/app/schemas.py ===
```python
from pydantic import BaseModel, Field
from typing import Optional
from datetime import datetime

class ProductCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    description: Optional[str] = None
    price: float = Field(..., gt=0)
    stock_quantity: int = Field(..., ge=0)

class ProductUpdate(BaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=100)
    description: Optional[str] = None
    price: Optional[float] = Field(None, gt=0)
    stock_quantity: Optional[int] = Field(None, ge=0)

class ProductRead(ProductCreate):
    id: int
    created_at: datetime
    updated_at: Optional[datetime] = None

    class Config:
        from_attributes = True

class InventoryCheckRequest(BaseModel):
    product_id: int
    quantity: int

class InventoryCheckResponse(BaseModel):
    product_id: int
    quantity: int
    available: bool
    price_per_unit: Optional[float] = None

class InventoryAdjustRequest(BaseModel):
    product_id: int
    quantity: int
```

=== FILE: inventory-api/app/crud.py ===
```python
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, update
from sqlalchemy.exc import NoResultFound
from .models import Product
from .schemas import ProductCreate, ProductUpdate
from typing import List, Optional

async def create_product(db: AsyncSession, product_in: ProductCreate) -> Product:
    product = Product(**product_in.model_dump())
    db.add(product)
    await db.commit()
    await db.refresh(product)
    return product

async def get_product(db: AsyncSession, product_id: int) -> Optional[Product]:
    result = await db.execute(select(Product).where(Product.id == product_id))
    return result.scalar_one_or_none()

async def get_products(db: AsyncSession, skip: int = 0, limit: int = 100) -> List[Product]:
    result = await db.execute(select(Product).offset(skip).limit(limit))
    return result.scalars().all()

async def update_product(db: AsyncSession, product_id: int, product_in: ProductUpdate) -> Optional[Product]:
    product = await get_product(db, product_id)
    if not product:
        return None
    update_data = product_in.model_dump(exclude_unset=True)
    for field, value in update_data.items():
        setattr(product, field, value)
    await db.commit()
    await db.refresh(product)
    return product

async def check_and_reserve_stock(db: AsyncSession, product_id: int, quantity: int) -> bool:
    """Atomically check and reserve stock (decrease stock_quantity). Returns True if successful."""
    # Use a single UPDATE with WHERE to ensure atomicity
    stmt = (
        update(Product)
        .where(Product.id == product_id)
        .where(Product.stock_quantity >= quantity)
        .values(stock_quantity=Product.stock_quantity - quantity)
        .execution_options(synchronize_session="fetch")
    )
    result = await db.execute(stmt)
    await db.commit()
    return result.rowcount > 0

async def release_stock(db: AsyncSession, product_id: int, quantity: int) -> bool:
    """Increase stock_quantity (release reservation)."""
    stmt = (
        update(Product)
        .where(Product.id == product_id)
        .values(stock_quantity=Product.stock_quantity + quantity)
        .execution_options(synchronize_session="fetch")
    )
    result = await db.execute(stmt)
    await db.commit()
    return result.rowcount > 0
```

=== FILE: inventory-api/app/main.py ===
```python
from fastapi import FastAPI, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession
from typing import List

from .database import get_db, init_db
from .models import Product
from .schemas import (
    ProductCreate, ProductRead, ProductUpdate,
    InventoryCheckRequest, InventoryCheckResponse, InventoryAdjustRequest
)
from .crud import (
    create_product, get_product, get_products, update_product,
    check_and_reserve_stock, release_stock
)

app = FastAPI(title="Inventory API", version="1.0.0")

@app.on_event("startup")
async def startup():
    await init_db()

# Product CRUD
@app.post("/products/", response_model=ProductRead, status_code=status.HTTP_201_CREATED)
async def create_new_product(product_in: ProductCreate, db: AsyncSession = Depends(get_db)):
    product = await create_product(db, product_in)
    return product

@app.get("/products/{product_id}", response_model=ProductRead)
async def read_product(product_id: int, db: AsyncSession = Depends(get_db)):
    product = await get_product(db, product_id)
    if not product:
        raise HTTPException(status_code=404, detail="Product not found")
    return product

@app.get("/products/", response_model=List[ProductRead])
async def list_products(skip: int = 0, limit: int = 100, db: AsyncSession = Depends(get_db)):
    products = await get_products(db, skip=skip, limit=limit)
    return products

@app.patch("/products/{product_id}", response_model=ProductRead)
async def update_existing_product(product_id: int, product_in: ProductUpdate, db: AsyncSession = Depends(get_db)):
    product = await update_product(db, product_id, product_in)
    if not product:
        raise HTTPException(status_code=404, detail="Product not found")
    return product

# Inventory operations for orders-api
@app.post("/inventory/check", response_model=InventoryCheckResponse)
async def check_inventory(request: InventoryCheckRequest, db: AsyncSession = Depends(get_db)):
    product = await get_product(db, request.product_id)
    if not product:
        raise HTTPException(status_code=404, detail="Product not found")
    available = product.stock_quantity >= request.quantity
    return InventoryCheckResponse(
        product_id=product.id,
        quantity=request.quantity,
        available=available,
        price_per_unit=float(product.price) if available else None
    )

@app.post("/inventory/reserve", status_code=status.HTTP_200_OK)
async def reserve_inventory(request: InventoryAdjustRequest, db: AsyncSession = Depends(get_db)):
    success = await check_and_reserve_stock(db, request.product_id, request.quantity)
    if not success:
        raise HTTPException(status_code=400, detail="Insufficient stock to reserve")
    return {"message": "Stock reserved successfully"}

@app.post("/inventory/release", status_code=status.HTTP_200_OK)
async def release_inventory(request: InventoryAdjustRequest, db: AsyncSession = Depends(get_db)):
    success = await release_stock(db, request.product_id, request.quantity)
    if not success:
        raise HTTPException(status_code=404, detail="Product not found")
    return {"message": "Stock released successfully"}

@app.get("/health")
async def health_check():
    return {"status": "ok"}
```

=== FILE: k8s/postgres-configmap.yaml ===
```yaml
apiVersion: v1
kind: ConfigMap
metadata:
  name: postgres-config
  labels:
    app: postgres
data:
  POSTGRES_DB: "postgres"
  POSTGRES_USER: "postgres"
```

=== FILE: k8s/postgres-secret.yaml ===
```yaml
apiVersion: v1
kind: Secret
metadata:
  name: postgres-secret
  labels:
    app: postgres
type: Opaque
stringData:
  POSTGRES_PASSWORD: "postgres"
```

=== FILE: k8s/postgres-deployment.yaml ===
```yaml
apiVersion: apps/v1
kind: Deployment
metadata:
  name: postgres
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
        envFrom:
        - configMapRef:
            name: postgres-config
        - secretRef:
            name: postgres-secret
        volumeMounts:
        - name: postgres-data
          mountPath: /var/lib/postgresql/data
        resources:
          requests:
            memory: "256Mi"
            cpu: "250m"
          limits:
            memory: "512Mi"
            cpu: "500m"
      volumes:
      - name: postgres-data
        persistentVolumeClaim:
          claimName: postgres-pvc
---
apiVersion: v1
kind: PersistentVolumeClaim
metadata:
  name: postgres-pvc
spec:
  accessModes:
    - ReadWriteOnce
  resources:
    requests:
      storage: 1Gi
```

=== FILE: k8s/postgres-service.yaml ===
```yaml
apiVersion: v1
kind: Service
metadata:
  name: postgres
  labels:
    app: postgres
spec:
  ports:
  - port: 5432
    targetPort: 5432
  selector:
    app: postgres
  clusterIP: None  # Headless service for direct pod access
```

=== FILE: k8s/inventory-api-deployment.yaml ===
```yaml
apiVersion: apps/v1
kind: Deployment
metadata:
  name: inventory-api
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
          value: "postgresql+asyncpg://postgres:postgres@postgres:5432/inventory"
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
            memory: "128Mi"
            cpu: "100m"
          limits:
            memory: "256Mi"
            cpu: "200m"
```

=== FILE: k8s/inventory-api-service.yaml ===
```yaml
apiVersion: v1
kind: Service
metadata:
  name: inventory-api
  labels:
    app: inventory-api
spec:
  ports:
  - port: 8000
    targetPort: 8000
  selector:
    app: inventory-api
```

=== FILE: k8s/orders-api-deployment.yaml ===
```yaml
apiVersion: apps/v1
kind: Deployment
metadata:
  name: orders-api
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
        env:
        - name: DATABASE_URL
          value: "postgresql+asyncpg://postgres:postgres@postgres:5432/orders"
        - name: INVENTORY_API_URL
          value: "http://inventory-api:8000"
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
            memory: "128Mi"
            cpu: "100m"
          limits:
            memory: "256Mi"
            cpu: "200m"
```

=== FILE: k8s/orders-api-service.yaml ===
```yaml
apiVersion: v1
kind: Service
metadata:
  name: orders-api
  labels:
    app: orders-api
spec:
  ports:
  - port: 8000
    targetPort: 8000
  selector:
    app: orders-api
  type: LoadBalancer  # Expose externally for testing
```