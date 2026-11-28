Below is a complete minimal two‑microservice FastAPI system (orders‑api & inventory‑api) backed by PostgreSQL, with Dockerfiles, `requirements.txt` files, and Kubernetes manifests.  
Each file is clearly delimited as requested.

---

=== FILE: orders-api/app/main.py ===
```python
import os
from fastapi import FastAPI, HTTPException, Depends
from pydantic import BaseModel
import httpx
from sqlalchemy.ext.asyncio import AsyncSession
from . import models, schemas, database, crud

app = FastAPI(title="Orders API")

# Dependency to get DB session
async def get_db() -> AsyncSession:
    async with database.async_session() as session:
        yield session

INVENTORY_URL = os.getenv("INVENTORY_URL", "http://inventory-service:8000")

class OrderCreate(BaseModel):
    item_id: int
    quantity: int

@app.post("/orders", response_model=schemas.OrderRead)
async def create_order(
    order: OrderCreate,
    db: AsyncSession = Depends(get_db)
):
    # 1. Check inventory
    async with httpx.AsyncClient() as client:
        resp = await client.get(f"{INVENTORY_URL}/items/{order.item_id}")
        if resp.status_code != 200:
            raise HTTPException(status_code=404, detail="Item not found in inventory")
        item = resp.json()
        if item["stock"] < order.quantity:
            raise HTTPException(status_code=400, detail="Insufficient stock")

        # 2. Reserve stock
        update_resp = await client.patch(
            f"{INVENTORY_URL}/items/{order.item_id}",
            json={"delta": -order.quantity},
        )
        if update_resp.status_code != 200:
            raise HTTPException(status_code=500, detail="Failed to reserve stock")

    # 3. Persist order
    db_order = await crud.create_order(db, order.item_id, order.quantity)
    await db.commit()
    await db.refresh(db_order)
    return db_order
```

---

=== FILE: orders-api/app/models.py ===
```python
from sqlalchemy import Column, Integer, String, DateTime, func
from .database import Base

class Order(Base):
    __tablename__ = "orders"

    id = Column(Integer, primary_key=True, index=True)
    item_id = Column(Integer, index=True, nullable=False)
    quantity = Column(Integer, nullable=False)
    status = Column(String, default="created")
    created_at = Column(DateTime(timezone=True), server_default=func.now())
```

---

=== FILE: orders-api/app/schemas.py ===
```python
from pydantic import BaseModel
from datetime import datetime

class OrderRead(BaseModel):
    id: int
    item_id: int
    quantity: int
    status: str
    created_at: datetime

    class Config:
        orm_mode = True
```

---

=== FILE: orders-api/app/database.py ===
```python
import os
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker, AsyncSession
from sqlalchemy.orm import declarative_base

POSTGRES_URL = os.getenv(
    "DATABASE_URL",
    "postgresql+asyncpg://postgres:postgres@postgres:5432/ordersdb"
)

engine = create_async_engine(POSTGRES_URL, echo=False, future=True)
async_session = async_sessionmaker(engine, expire_on_commit=False)

Base = declarative_base()
```

---

=== FILE: orders-api/app/crud.py ===
```python
from sqlalchemy import insert
from sqlalchemy.ext.asyncio import AsyncSession
from . import models

async def create_order(db: AsyncSession, item_id: int, quantity: int) -> models.Order:
    stmt = insert(models.Order).values(item_id=item_id, quantity=quantity)
    result = await db.execute(stmt)
    order_id = result.inserted_primary_key[0]
    return await db.get(models.Order, order_id)
```

---

=== FILE: orders-api/requirements.txt ===
```
fastapi==0.110.*
uvicorn[standard]==0.29.*
SQLAlchemy[asyncio]==2.0.*
asyncpg==0.29.*
httpx==0.27.*
pydantic==2.6.*
```

---

=== FILE: orders-api/Dockerfile ===
```dockerfile
# syntax=docker/dockerfile:1
FROM python:3.11-slim

# Install system dependencies
RUN apt-get update && apt-get install -y --no-install-recommends gcc libpq-dev && \
    rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Install Python dependencies
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy source code
COPY app ./app

EXPOSE 8000

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
```

---

=== FILE: inventory-api/app/main.py ===
```python
import os
from fastapi import FastAPI, HTTPException, Depends
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession
from . import models, schemas, database, crud

app = FastAPI(title="Inventory API")

async def get_db() -> AsyncSession:
    async with database.async_session() as session:
        yield session

class StockDelta(BaseModel):
    delta: int  # positive to add stock, negative to subtract

@app.get("/items/{item_id}", response_model=schemas.ItemRead)
async def read_item(item_id: int, db: AsyncSession = Depends(get_db)):
    item = await crud.get_item(db, item_id)
    if not item:
        raise HTTPException(status_code=404, detail="Item not found")
    return item

@app.patch("/items/{item_id}", response_model=schemas.ItemRead)
async def adjust_stock(item_id: int, payload: StockDelta, db: AsyncSession = Depends(get_db)):
    item = await crud.get_item(db, item_id)
    if not item:
        raise HTTPException(status_code=404, detail="Item not found")
    if item.stock + payload.delta < 0:
        raise HTTPException(status_code=400, detail="Insufficient stock")
    await crud.update_stock(db, item_id, payload.delta)
    await db.commit()
    item = await crud.get_item(db, item_id)
    return item
```

---

=== FILE: inventory-api/app/models.py ===
```python
from sqlalchemy import Column, Integer, String
from .database import Base

class Item(Base):
    __tablename__ = "items"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String, nullable=False)
    stock = Column(Integer, default=0, nullable=False)
```

---

=== FILE: inventory-api/app/schemas.py ===
```python
from pydantic import BaseModel

class ItemRead(BaseModel):
    id: int
    name: str
    stock: int

    class Config:
        orm_mode = True
```

---

=== FILE: inventory-api/app/database.py ===
```python
import os
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker, AsyncSession
from sqlalchemy.orm import declarative_base

POSTGRES_URL = os.getenv(
    "DATABASE_URL",
    "postgresql+asyncpg://postgres:postgres@postgres:5432/inventorydb"
)

engine = create_async_engine(POSTGRES_URL, echo=False, future=True)
async_session = async_sessionmaker(engine, expire_on_commit=False)

Base = declarative_base()
```

---

=== FILE: inventory-api/app/crud.py ===
```python
from sqlalchemy import select, update, insert
from sqlalchemy.ext.asyncio import AsyncSession
from . import models

async def get_item(db: AsyncSession, item_id: int):
    result = await db.execute(select(models.Item).where(models.Item.id == item_id))
    return result.scalar_one_or_none()

async def update_stock(db: AsyncSession, item_id: int, delta: int):
    stmt = (
        update(models.Item)
        .where(models.Item.id == item_id)
        .values(stock=models.Item.stock + delta)
    )
    await db.execute(stmt)

# Optional: seed data helper
async def seed_items(db: AsyncSession):
    items = [
        {"id": 1, "name": "Widget", "stock": 100},
        {"id": 2, "name": "Gadget", "stock": 50},
    ]
    for itm in items:
        await db.execute(insert(models.Item).values(**itm))
    await db.commit()
```

---

=== FILE: inventory-api/requirements.txt ===
```
fastapi==0.110.*
uvicorn[standard]==0.29.*
SQLAlchemy[asyncio]==2.0.*
asyncpg==0.29.*
pydantic==2.6.*
```

---

=== FILE: inventory-api/Dockerfile ===
```dockerfile
# syntax=docker/dockerfile:1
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
apiVersion: v1
kind: Namespace
metadata:
  name: ecommerce
```

---

=== FILE: k8s/postgres-deployment.yaml ===
```yaml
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
          image: postgres:15-alpine
          env:
            - name: POSTGRES_USER
              value: "postgres"
            - name: POSTGRES_PASSWORD
              value: "postgres"
            - name: POSTGRES_DB
              value: "postgres"
          ports:
            - containerPort: 5432
          volumeMounts:
            - name: pgdata
              mountPath: /var/lib/postgresql/data
      volumes:
        - name: pgdata
          emptyDir: {}
---
apiVersion: v1
kind: Service
metadata:
  name: postgres
  namespace: ecommerce
spec:
  selector:
    app: postgres
  ports:
    - port: 5432
      targetPort: 5432
```

---

=== FILE: k8s/inventory-deployment.yaml ===
```yaml
apiVersion: apps/v1
kind: Deployment
metadata:
  name: inventory-api
  namespace: ecommerce
spec:
  replicas: 1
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
          image: inventory-api:latest   # Build & push this image beforehand
          env:
            - name: DATABASE_URL
              value: "postgresql+asyncpg://postgres:postgres@postgres:5432/inventorydb"
          ports:
            - containerPort: 8000
          readinessProbe:
            httpGet:
              path: /items/1
              port: 8000
            initialDelaySeconds: 5
            periodSeconds: 10
---
apiVersion: v1
kind: Service
metadata:
  name: inventory-service
  namespace: ecommerce
spec:
  selector:
    app: inventory-api
  ports:
    - port: 8000
      targetPort: 8000
  type: ClusterIP
```

---

