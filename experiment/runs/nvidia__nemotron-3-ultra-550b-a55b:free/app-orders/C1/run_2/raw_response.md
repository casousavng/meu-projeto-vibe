=== FILE: inventory-api/requirements.txt ===
```text
fastapi==0.109.0
uvicorn[standard]==0.27.0
sqlalchemy==2.0.25
asyncpg==0.29.0
pydantic==2.5.3
pydantic-settings==2.1.0
httpx==0.26.0
```

=== FILE: inventory-api/Dockerfile ===
```dockerfile
FROM python:3.11-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

EXPOSE 8000

CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]
```

=== FILE: inventory-api/database.py ===
```python
from sqlalchemy.ext.asyncio import create_async_engine, AsyncSession, async_sessionmaker
from sqlalchemy.orm import declarative_base
from pydantic_settings import BaseSettings
from typing import AsyncGenerator

class Settings(BaseSettings):
    DATABASE_URL: str = "postgresql+asyncpg://postgres:postgres@localhost:5432/inventory_db"

    class Config:
        env_file = ".env"

settings = Settings()

engine = create_async_engine(settings.DATABASE_URL, echo=True)
AsyncSessionLocal = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

Base = declarative_base()

async def get_db() -> AsyncGenerator[AsyncSession, None]:
    async with AsyncSessionLocal() as session:
        yield session

async def init_db():
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
```

=== FILE: inventory-api/models.py ===
```python
from sqlalchemy import Column, Integer, String, Numeric
from database import Base

class Product(Base):
    __tablename__ = "products"

    id = Column(Integer, primary_key=True, index=True)
    sku = Column(String, unique=True, index=True, nullable=False)
    name = Column(String, nullable=False)
    quantity = Column(Integer, default=0, nullable=False)
    price = Column(Numeric(10, 2), nullable=False)
```

=== FILE: inventory-api/schemas.py ===
```python
from pydantic import BaseModel, ConfigDict
from typing import Optional
from decimal import Decimal

class ProductBase(BaseModel):
    sku: str
    name: str
    quantity: int
    price: Decimal

class ProductCreate(ProductBase):
    pass

class ProductUpdate(BaseModel):
    name: Optional[str] = None
    quantity: Optional[int] = None
    price: Optional[Decimal] = None

class ProductResponse(ProductBase):
    id: int
    model_config = ConfigDict(from_attributes=True)
```

=== FILE: inventory-api/main.py ===
```python
from fastapi import FastAPI, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from typing import List
from contextlib import asynccontextmanager

from database import get_db, init_db
from models import Product
from schemas import ProductCreate, ProductUpdate, ProductResponse

@asynccontextmanager
async def lifespan(app: FastAPI):
    await init_db()
    yield

app = FastAPI(title="Inventory API", lifespan=lifespan)

@app.post("/products/", response_model=ProductResponse, status_code=status.HTTP_201_CREATED)
async def create_product(product: ProductCreate, db: AsyncSession = Depends(get_db)):
    db_product = Product(**product.model_dump())
    db.add(db_product)
    await db.commit()
    await db.refresh(db_product)
    return db_product

@app.get("/products/", response_model=List[ProductResponse])
async def list_products(skip: int = 0, limit: int = 100, db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(Product).offset(skip).limit(limit))
    return result.scalars().all()

@app.get("/products/{sku}", response_model=ProductResponse)
async def get_product(sku: str, db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(Product).where(Product.sku == sku))
    product = result.scalar_one_or_none()
    if not product:
        raise HTTPException(status_code=404, detail="Product not found")
    return product

@app.patch("/products/{sku}", response_model=ProductResponse)
async def update_product(sku: str, product_update: ProductUpdate, db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(Product).where(Product.sku == sku))
    product = result.scalar_one_or_none()
    if not product:
        raise HTTPException(status_code=404, detail="Product not found")
    
    update_data = product_update.model_dump(exclude_unset=True)
    for field, value in update_data.items():
        setattr(product, field, value)
    
    await db.commit()
    await db.refresh(product)
    return product

@app.post("/products/{sku}/reserve", response_model=ProductResponse)
async def reserve_product(sku: str, quantity: int, db: AsyncSession = Depends(get_db)):
    if quantity <= 0:
        raise HTTPException(status_code=400, detail="Quantity must be positive")
    
    result = await db.execute(select(Product).where(Product.sku == sku))
    product = result.scalar_one_or_none()
    if not product:
        raise HTTPException(status_code=404, detail="Product not found")
    
    if product.quantity < quantity:
        raise HTTPException(status_code=400, detail="Insufficient inventory")
    
    product.quantity -= quantity
    await db.commit()
    await db.refresh(product)
    return product

@app.post("/products/{sku}/release", response_model=ProductResponse)
async def release_product(sku: str, quantity: int, db: AsyncSession = Depends(get_db)):
    if quantity <= 0:
        raise HTTPException(status_code=400, detail="Quantity must be positive")
    
    result = await db.execute(select(Product).where(Product.sku == sku))
    product = result.scalar_one_or_none()
    if not product:
        raise HTTPException(status_code=404, detail="Product not found")
    
    product.quantity += quantity
    await db.commit()
    await db.refresh(product)
    return product
```

=== FILE: orders-api/requirements.txt ===
```text
fastapi==0.109.0
uvicorn[standard]==0.27.0
sqlalchemy==2.0.25
asyncpg==0.29.0
pydantic==2.5.3
pydantic-settings==2.1.0
httpx==0.26.0
```

=== FILE: orders-api/Dockerfile ===
```dockerfile
FROM python:3.11-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

EXPOSE 8000

CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]
```

=== FILE: orders-api/database.py ===
```python
from sqlalchemy.ext.asyncio import create_async_engine, AsyncSession, async_sessionmaker
from sqlalchemy.orm import declarative_base
from pydantic_settings import BaseSettings
from typing import AsyncGenerator

class Settings(BaseSettings):
    DATABASE_URL: str = "postgresql+asyncpg://postgres:postgres@localhost:5432/orders_db"

    class Config:
        env_file = ".env"

settings = Settings()

engine = create_async_engine(settings.DATABASE_URL, echo=True)
AsyncSessionLocal = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

Base = declarative_base()

async def get_db() -> AsyncGenerator[AsyncSession, None]:
    async with AsyncSessionLocal() as session:
        yield session

async def init_db():
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
```

=== FILE: orders-api/models.py ===
```python
from sqlalchemy import Column, Integer, String, Numeric, DateTime, ForeignKey, Enum as SQLEnum
from sqlalchemy.orm import relationship
from datetime import datetime
import enum
from database import Base

class OrderStatus(str, enum.Enum):
    PENDING = "PENDING"
    CONFIRMED = "CONFIRMED"
    CANCELLED = "CANCELLED"

class Order(Base):
    __tablename__ = "orders"

    id = Column(Integer, primary_key=True, index=True)
    customer_name = Column(String, nullable=False)
    customer_email = Column(String, nullable=False)
    status = Column(SQLEnum(OrderStatus), default=OrderStatus.PENDING, nullable=False)
    total_amount = Column(Numeric(10, 2), default=0, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)

    items = relationship("OrderItem", back_populates="order", cascade="all, delete-orphan")

class OrderItem(Base):
    __tablename__ = "order_items"

    id = Column(Integer, primary_key=True, index=True)
    order_id = Column(Integer, ForeignKey("orders.id", ondelete="CASCADE"), nullable=False)
    product_sku = Column(String, nullable=False)
    product_name = Column(String, nullable=False)
    quantity = Column(Integer, nullable=False)
    unit_price = Column(Numeric(10, 2), nullable=False)
    line_total = Column(Numeric(10, 2), nullable=False)

    order = relationship("Order", back_populates="items")
```

=== FILE: orders-api/schemas.py ===
```python
from pydantic import BaseModel, ConfigDict, EmailStr
from typing import List, Optional
from decimal import Decimal
from datetime import datetime
from enum import Enum

class OrderStatus(str, Enum):
    PENDING = "PENDING"
    CONFIRMED = "CONFIRMED"
    CANCELLED = "CANCELLED"

class OrderItemBase(BaseModel):
    product_sku: str
    quantity: int

class OrderItemCreate(OrderItemBase):
    pass

class OrderItemResponse(OrderItemBase):
    id: int
    product_name: str
    unit_price: Decimal
    line_total: Decimal
    model_config = ConfigDict(from_attributes=True)

class OrderCreate(BaseModel):
    customer_name: str
    customer_email: EmailStr
    items: List[OrderItemCreate]

class OrderUpdate(BaseModel):
    customer_name: Optional[str] = None
    customer_email: Optional[EmailStr] = None
    status: Optional[OrderStatus] = None

class OrderResponse(BaseModel):
    id: int
    customer_name: str
    customer_email: str
    status: OrderStatus
    total_amount: Decimal
    created_at: datetime
    updated_at: datetime
    items: List[OrderItemResponse]
    model_config = ConfigDict(from_attributes=True)
```

=== FILE: orders-api/main.py ===
```python
from fastapi import FastAPI, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from typing import List
from contextlib import asynccontextmanager
import httpx
from decimal import Decimal

from database import get_db, init_db
from models import Order, OrderItem, OrderStatus
from schemas import OrderCreate, OrderUpdate, OrderResponse, OrderItemCreate

INVENTORY_API_URL = "http://inventory-api:8000"

@asynccontextmanager
async def lifespan(app: FastAPI):
    await init_db()
    yield

app = FastAPI(title="Orders API", lifespan=lifespan)

async def check_and_reserve_inventory(items: List[OrderItemCreate], client: httpx.AsyncClient) -> List[dict]:
    """Check inventory availability and reserve items. Returns list of product details."""
    product_details = []
    for item in items:
        # Check product exists and get details
        resp = await client.get(f"{INVENTORY_API_URL}/products/{item.product_sku}")
        if resp.status_code == 404:
            raise HTTPException(status_code=404, detail=f"Product {item.product_sku} not found")
        if resp.status_code != 200:
            raise HTTPException(status_code=502, detail="Inventory service error")
        
        product = resp.json()
        if product["quantity"] < item.quantity:
            # Release any already reserved items for this order
            for reserved in product_details:
                await client.post(f"{INVENTORY_API_URL}/products/{reserved['sku']}/release", json={"quantity": reserved["reserved_qty"]})
            raise HTTPException(status_code=400, detail=f"Insufficient inventory for {item.product_sku}")
        
        # Reserve the quantity
        reserve_resp = await client.post(f"{INVENTORY_API_URL}/products/{item.product_sku}/reserve", json={"quantity": item.quantity})
        if reserve_resp.status_code != 200:
            # Release any already reserved items
            for reserved in product_details:
                await client.post(f"{INVENTORY_API_URL}/products/{reserved['sku']}/release", json={"quantity": reserved["reserved_qty"]})
            raise HTTPException(status_code=502, detail="Failed to reserve inventory")
        
        product_details.append({
            "sku": item.product_sku,
            "name": product["name"],
            "price": Decimal(str(product["price"])),
            "reserved_qty": item.quantity
        })
    return product_details

async def release_inventory(product_details: List[dict], client: httpx.AsyncClient):
    """Release reserved inventory."""
    for product in product_details:
        await client.post(f"{INVENTORY_API_URL}/products/{product['sku']}/release", json={"quantity": product["reserved_qty"]})

@app.post("/orders/", response_model=OrderResponse, status_code=status.HTTP_201_CREATED)
async def create_order(order: OrderCreate, db: AsyncSession = Depends(get_db)):
    async with httpx.AsyncClient(timeout=10.0) as client:
        # Reserve inventory
        product_details = await check_and_reserve_inventory(order.items, client)
        
        try:
            # Calculate total
            total_amount = sum(p["price"] * p["reserved_qty"] for p in product_details)
            
            # Create order
            db_order = Order(
                customer_name=order.customer_name,
                customer_email=order.customer_email,
                status=OrderStatus.CONFIRMED,
                total_amount=total_amount
            )
            db.add(db_order)
            await db.flush()  # Get order ID
            
            # Create order items
            for item, product in zip(order.items, product_details):
                line_total = product["price"] * item.quantity
                db_item = OrderItem(
                    order_id=db_order.id,
                    product_sku=item.product_sku,
                    product_name=product["name"],
                    quantity=item.quantity,
                    unit_price=product["price"],
                    line_total=line_total
                )
                db.add(db_item)
            
            await db.commit()
            await db.refresh(db_order)
            return db_order
            
        except Exception as e:
            # Release inventory on any error
            await release_inventory(product_details, client)
            await db.rollback()
            raise HTTPException(status_code=500, detail=f"Order creation failed: {str(e)}")

@app.get("/orders/", response_model=List[OrderResponse])
async def list_orders(skip: int = 0, limit: int = 100, db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(Order).offset(skip).limit(limit))
    return result.scalars().all()

@app.get("/orders/{order_id}", response_model=OrderResponse)
async def get_order(order_id: int, db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(Order).where(Order.id == order_id))
    order = result.scalar_one_or_none()
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")
    return order

@app.patch("/orders/{order_id}", response_model=OrderResponse)
async def update_order(order_id: int, order_update: OrderUpdate, db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(Order).where(Order.id == order_id))
    order = result.scalar_one_or_none()
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")
    
    # If cancelling a confirmed order, release inventory
    if order_update.status == OrderStatus.CANCELLED and order.status == OrderStatus.CONFIRMED:
        async with httpx.AsyncClient(timeout=10.0) as client:
            for item in order.items:
                await client.post(f"{INVENTORY_API_URL}/products/{item.product_sku}/release", json={"quantity": item.quantity})
    
    update_data = order_update.model_dump(exclude_unset=True)
    for field, value in update_data.items():
        setattr(order, field, value)
    
    await db.commit()
    await db.refresh(order)
    return order

@app.delete("/orders/{order_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_order(order_id: int, db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(Order).where(Order.id == order_id))
    order = result.scalar_one_or_none()
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")
    
    # If order was confirmed, release inventory
    if order.status == OrderStatus.CONFIRMED:
        async with httpx.AsyncClient(timeout=10.0) as client:
            for item in order.items:
                await client.post(f"{INVENTORY_API_URL}/products/{item.product_sku}/release", json={"quantity": item.quantity})
    
    await db.delete(order)
    await db.commit()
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
        image: postgres:15-alpine
        ports:
        - containerPort: 5432
        envFrom:
        - configMapRef:
            name: postgres-config
        volumeMounts:
        - name: postgres-data
          mountPath: /var/lib/postgresql/data
        - name: init-scripts
          mountPath: /docker-entrypoint-initdb.d
      volumes:
      - name: postgres-data
        persistentVolumeClaim:
          claimName: postgres-pvc
      - name: init-scripts
        configMap:
          name: postgres-init-scripts
```

=== FILE: k8s/postgres-init-configmap.yaml ===
```yaml
apiVersion: v1
kind: ConfigMap
metadata:
  name: postgres-init-scripts
  labels:
    app: postgres
data:
  init-databases.sql: |
    CREATE DATABASE inventory_db;
    CREATE DATABASE orders_db;
    GRANT ALL PRIVILEGES ON DATABASE inventory_db TO postgres;
    GRANT ALL PRIVILEGES ON DATABASE orders_db TO postgres;
```

=== FILE: k8s/postgres-pvc.yaml ===
```yaml
apiVersion: v1
kind: PersistentVolumeClaim
metadata:
  name: postgres-pvc
  labels:
    app: postgres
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
          value: "postgresql+asyncpg://postgres:postgres@postgres:5432/inventory_db"
        readinessProbe:
          httpGet:
            path: /docs
            port: 8000
          initialDelaySeconds: 5
          periodSeconds: 10
        livenessProbe:
          httpGet:
            path: /docs
            port: 8000
          initialDelaySeconds: 15
          periodSeconds: 20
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
          value: "postgresql+asyncpg://postgres:postgres@postgres:5432/orders_db"
        readinessProbe:
          httpGet:
            path: /docs
            port: 8000
          initialDelaySeconds: 5
          periodSeconds: 10
        livenessProbe:
          httpGet:
            path: /docs
            port: 8000
          initialDelaySeconds: 15
          periodSeconds: 20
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
```

=== FILE: k8s/kustomization.yaml ===
```yaml
apiVersion: kustomize.config.k8s.io/v1beta1
kind: Kustomization

resources:
  - postgres-configmap.yaml
  - postgres-init-configmap.yaml
  - postgres-pvc.yaml
  - postgres-deployment.yaml
  - postgres-service.yaml
  - inventory-api-deployment.yaml
  - inventory-api-service.yaml
  - orders-api-deployment.yaml
  - orders-api-service.yaml

commonLabels:
  system: microservices-demo
```