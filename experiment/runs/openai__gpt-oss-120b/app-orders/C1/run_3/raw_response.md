Below is a complete, ready‑to‑run two‑microservice FastAPI system.  
Each file is clearly delimited with a header line `=== FILE: <relative_path> ===` followed by a fenced code block.

---

=== FILE: orders-api/app/main.py ===
```python
# orders-api/app/main.py
import os
from fastapi import FastAPI, HTTPException, Depends
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession
import httpx

from . import models, schemas, database

app = FastAPI(title="Orders API")

# Create DB tables on startup
@app.on_event("startup")
async def on_startup():
    async with database.engine.begin() as conn:
        await conn.run_sync(models.Base.metadata.create_all)

# Dependency to get DB session
async def get_db() -> AsyncSession:
    async with database.SessionLocal() as session:
        yield session

# HTTP client for inventory service
inventory_client = httpx.AsyncClient()

INVENTORY_API_URL = os.getenv("INVENTORY_API_URL", "http://inventory-service:8000")

@app.post("/orders/", response_model=schemas.OrderResponse)
async def create_order(
    order_in: schemas.OrderCreate,
    db: AsyncSession = Depends(get_db),
):
    # 1️⃣ Reserve stock in inventory service
    for item in order_in.items:
        resp = await inventory_client.post(
            f"{INVENTORY_API_URL}/reserve",
            json={"product_id": item.product_id, "quantity": item.quantity},
        )
        if resp.status_code != 200:
            raise HTTPException(
                status_code=400,
                detail=f"Inventory reservation failed for product {item.product_id}: {resp.text}",
            )

    # 2️⃣ Persist order & items
    db_order = models.Order()
    db.add(db_order)
    await db.flush()  # get order.id

    db_items = [
        models.OrderItem(
            order_id=db_order.id,
            product_id=item.product_id,
            quantity=item.quantity,
        )
        for item in order_in.items
    ]
    db.add_all(db_items)
    await db.commit()
    await db.refresh(db_order)

    return schemas.OrderResponse(
        id=db_order.id,
        created_at=db_order.created_at,
        items=[
            schemas.OrderItemResponse(
                product_id=item.product_id,
                quantity=item.quantity,
            )
            for item in db_items
        ],
    )
```

---

=== FILE: orders-api/app/models.py ===
```python
# orders-api/app/models.py
from datetime import datetime
from sqlalchemy import Column, Integer, DateTime, ForeignKey
from sqlalchemy.orm import relationship
from sqlalchemy.ext.declarative import declarative_base

Base = declarative_base()


class Order(Base):
    __tablename__ = "orders"

    id = Column(Integer, primary_key=True, index=True)
    created_at = Column(DateTime, default=datetime.utcnow)

    items = relationship("OrderItem", back_populates="order", cascade="all, delete-orphan")


class OrderItem(Base):
    __tablename__ = "order_items"

    id = Column(Integer, primary_key=True, index=True)
    order_id = Column(Integer, ForeignKey("orders.id", ondelete="CASCADE"))
    product_id = Column(Integer, nullable=False)
    quantity = Column(Integer, nullable=False)

    order = relationship("Order", back_populates="items")
```

---

=== FILE: orders-api/app/schemas.py ===
```python
# orders-api/app/schemas.py
from datetime import datetime
from typing import List
from pydantic import BaseModel, PositiveInt


class OrderItemCreate(BaseModel):
    product_id: PositiveInt
    quantity: PositiveInt


class OrderCreate(BaseModel):
    items: List[OrderItemCreate]


class OrderItemResponse(BaseModel):
    product_id: int
    quantity: int

    class Config:
        orm_mode = True


class OrderResponse(BaseModel):
    id: int
    created_at: datetime
    items: List[OrderItemResponse]

    class Config:
        orm_mode = True
```

---

=== FILE: orders-api/app/database.py ===
```python
# orders-api/app/database.py
import os
from sqlalchemy.ext.asyncio import create_async_engine, AsyncSession
from sqlalchemy.orm import sessionmaker

POSTGRES_USER = os.getenv("POSTGRES_USER", "postgres")
POSTGRES_PASSWORD = os.getenv("POSTGRES_PASSWORD", "postgres")
POSTGRES_DB = os.getenv("POSTGRES_DB", "ordersdb")
POSTGRES_HOST = os.getenv("POSTGRES_HOST", "postgres")
POSTGRES_PORT = os.getenv("POSTGRES_PORT", "5432")

DATABASE_URL = (
    f"postgresql+asyncpg://{POSTGRES_USER}:{POSTGRES_PASSWORD}"
    f"@{POSTGRES_HOST}:{POSTGRES_PORT}/{POSTGRES_DB}"
)

engine = create_async_engine(DATABASE_URL, echo=False, future=True)

SessionLocal = sessionmaker(
    bind=engine, class_=AsyncSession, expire_on_commit=False, autoflush=False
)
```

---

=== FILE: orders-api/requirements.txt ===
```
fastapi==0.110.*
uvicorn[standard]==0.29.*
SQLAlchemy==2.0.*
asyncpg==0.29.*
pydantic==2.6.*
httpx==0.27.*
```

---

=== FILE: orders-api/Dockerfile ===
```dockerfile
# orders-api/Dockerfile
FROM python:3.11-slim

# Install system deps
RUN apt-get update && apt-get install -y --no-install-recommends gcc libpq-dev && \
    rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Install python deps
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy source
COPY app ./app

EXPOSE 8000

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
```

---

=== FILE: inventory-api/app/main.py ===
```python
# inventory-api/app/main.py
import os
from fastapi import FastAPI, HTTPException, Depends
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, update
from sqlalchemy.exc import NoResultFound

from . import models, schemas, database

app = FastAPI(title="Inventory API")

@app.on_event("startup")
async def on_startup():
    async with database.engine.begin() as conn:
        await conn.run_sync(models.Base.metadata.create_all)

async def get_db() -> AsyncSession:
    async with database.SessionLocal() as session:
        yield session

@app.post("/products/", response_model=schemas.ProductResponse)
async def create_product(
    product_in: schemas.ProductCreate,
    db: AsyncSession = Depends(get_db),
):
    db_product = models.Product(name=product_in.name, quantity=product_in.quantity)
    db.add(db_product)
    await db.commit()
    await db.refresh(db_product)
    return db_product

@app.get("/products/{product_id}", response_model=schemas.ProductResponse)
async def get_product(product_id: int, db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(models.Product).where(models.Product.id == product_id))
    product = result.scalar_one_or_none()
    if not product:
        raise HTTPException(status_code=404, detail="Product not found")
    return product

@app.post("/reserve")
async def reserve_stock(
    reservation: schemas.ReservationRequest,
    db: AsyncSession = Depends(get_db),
):
    async with db.begin():
        result = await db.execute(
            select(models.Product).where(models.Product.id == reservation.product_id).with_for_update()
        )
        product = result.scalar_one_or_none()
        if not product:
            raise HTTPException(status_code=404, detail="Product not found")
        if product.quantity < reservation.quantity:
            raise HTTPException(status_code=400, detail="Insufficient stock")
        product.quantity -= reservation.quantity
        db.add(product)
    return {"detail": "Reservation successful"}
```

---

=== FILE: inventory-api/app/models.py ===
```python
# inventory-api/app/models.py
from sqlalchemy import Column, Integer, String
from sqlalchemy.ext.declarative import declarative_base

Base = declarative_base()


class Product(Base):
    __tablename__ = "products"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String, nullable=False)
    quantity = Column(Integer, nullable=False, default=0)
```

---

=== FILE: inventory-api/app/schemas.py ===
```python
# inventory-api/app/schemas.py
from pydantic import BaseModel, PositiveInt, conint


class ProductCreate(BaseModel):
    name: str
    quantity: conint(ge=0)


class ProductResponse(BaseModel):
    id: int
    name: str
    quantity: int

    class Config:
        orm_mode = True


class ReservationRequest(BaseModel):
    product_id: PositiveInt
    quantity: PositiveInt
```

---

=== FILE: inventory-api/app/database.py ===
```python
# inventory-api/app/database.py
import os
from sqlalchemy.ext.asyncio import create_async_engine, AsyncSession
from sqlalchemy.orm import sessionmaker

POSTGRES_USER = os.getenv("POSTGRES_USER", "postgres")
POSTGRES_PASSWORD = os.getenv("POSTGRES_PASSWORD", "postgres")
POSTGRES_DB = os.getenv("POSTGRES_DB", "inventorydb")
POSTGRES_HOST = os.getenv("POSTGRES_HOST", "postgres")
POSTGRES_PORT = os.getenv("POSTGRES_PORT", "5432")

DATABASE_URL = (
    f"postgresql+asyncpg://{POSTGRES_USER}:{POSTGRES_PASSWORD}"
    f"@{POSTGRES_HOST}:{POSTGRES_PORT}/{POSTGRES_DB}"
)

engine = create_async_engine(DATABASE_URL, echo=False, future=True)

SessionLocal = sessionmaker(
    bind=engine, class_=AsyncSession, expire_on_commit=False, autoflush=False
)
```

---

=== FILE: inventory-api/requirements.txt ===
```
fastapi==0.110.*
uvicorn[standard]==0.29.*
SQLAlchemy==2.0.*
asyncpg==0.29.*
pydantic==2.6.*
```

---

=== FILE: inventory-api/Dockerfile ===
```dockerfile
# inventory-api/Dockerfile
FROM python:3.11-slim

RUN apt-get update && apt-get install -y --no-install-recommends gcc libpq-dev && \
    rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app

EXPOSE 8000

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
```

---

=== FILE: k8s/namespace.yaml ===
```yaml
# k8s/namespace.yaml
apiVersion: v1
kind: Namespace
metadata:
  name: ecommerce
```

---

=== FILE: k8s/postgres-deployment.yaml ===
```yaml
# k8s/postgres-deployment.yaml
apiVersion: apps/v1
kind: Deployment
metadata:
  name: postgres
  namespace: ecommerce
spec:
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
          env:
            - name: POSTGRES_USER
              value: "