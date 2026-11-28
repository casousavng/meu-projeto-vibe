Below is a complete minimal example of a two‑microservice FastAPI system ( **orders‑api** and **inventory‑api** ) backed by PostgreSQL.  
Each file is clearly delimited with a header line `=== FILE: <relative_path> ===` followed by a fenced code block.

---

=== FILE: orders-api/app/database.py ===
```python
import os
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, create_async_engine
from sqlalchemy.orm import sessionmaker

POSTGRES_USER = os.getenv("POSTGRES_USER", "postgres")
POSTGRES_PASSWORD = os.getenv("POSTGRES_PASSWORD", "postgres")
POSTGRES_DB = os.getenv("POSTGRES_DB", "orders")
POSTGRES_HOST = os.getenv("POSTGRES_HOST", "orders-db")
POSTGRES_PORT = os.getenv("POSTGRES_PORT", "5432")

DATABASE_URL = (
    f"postgresql+asyncpg://{POSTGRES_USER}:{POSTGRES_PASSWORD}"
    f"@{POSTGRES_HOST}:{POSTGRES_PORT}/{POSTGRES_DB}"
)

engine: AsyncEngine = create_async_engine(DATABASE_URL, echo=False, future=True)

AsyncSessionLocal = sessionmaker(
    bind=engine, class_=AsyncSession, expire_on_commit=False
)

async def get_db() -> AsyncSession:
    async with AsyncSessionLocal() as session:
        yield session
```

---

=== FILE: orders-api/app/models.py ===
```python
import datetime
from sqlalchemy import Column, Integer, String, DateTime, ForeignKey
from sqlalchemy.orm import declarative_base

Base = declarative_base()

class Order(Base):
    __tablename__ = "orders"

    id = Column(Integer, primary_key=True, index=True)
    item_id = Column(Integer, nullable=False)
    quantity = Column(Integer, nullable=False)
    status = Column(String, default="pending")
    created_at = Column(DateTime, default=datetime.datetime.utcnow)
```

---

=== FILE: orders-api/app/schemas.py ===
```python
from pydantic import BaseModel, PositiveInt

class OrderCreate(BaseModel):
    item_id: PositiveInt
    quantity: PositiveInt

class OrderRead(BaseModel):
    id: int
    item_id: int
    quantity: int
    status: str

    class Config:
        orm_mode = True
```

---

=== FILE: orders-api/app/main.py ===
```python
import os
import httpx
from fastapi import FastAPI, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession
from . import models, schemas, database

app = FastAPI(title="Orders API")

# Ensure tables are created at startup
@app.on_event("startup")
async def on_startup():
    async with database.engine.begin() as conn:
        await conn.run_sync(models.Base.metadata.create_all)

INVENTORY_URL = os.getenv("INVENTORY_URL", "http://inventory-api:8000")

@app.post("/orders", response_model=schemas.OrderRead, status_code=status.HTTP_201_CREATED)
async def create_order(
    order_in: schemas.OrderCreate,
    db: AsyncSession = Depends(database.get_db),
):
    # 1️⃣ Verify stock with inventory‑api
    async with httpx.AsyncClient() as client:
        resp = await client.get(f"{INVENTORY_URL}/items/{order_in.item_id}")
    if resp.status_code != 200:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Item not found in inventory",
        )
    item = resp.json()
    if item["quantity"] < order_in.quantity:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Insufficient stock",
        )

    # 2️⃣ Reserve stock (simple decrement)
    async with httpx.AsyncClient() as client:
        adjust_resp = await client.put(
            f"{INVENTORY_URL}/items/{order_in.item_id}/adjust",
            json={"delta": -order_in.quantity},
        )
    if adjust_resp.status_code != 200:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to reserve stock",
        )

    # 3️⃣ Persist order
    new_order = models.Order(
        item_id=order_in.item_id,
        quantity=order_in.quantity,
        status="confirmed",
    )
    db.add(new_order)
    await db.commit()
    await db.refresh(new_order)
    return new_order
```

---

=== FILE: orders-api/requirements.txt ===
```
fastapi
uvicorn[standard]
sqlalchemy[asyncio]
asyncpg
httpx
pydantic
```

---

=== FILE: orders-api/Dockerfile ===
```dockerfile
# syntax=docker/dockerfile:1
FROM python:3.11-slim

# Install system dependencies (needed for asyncpg)
RUN apt-get update && apt-get install -y --no-install-recommends gcc libpq-dev && \
    rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Install Python dependencies
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy source code
COPY app ./app

EXPOSE 8000

# Run with uvicorn
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
```

---

=== FILE: orders-api/k8s/deployment.yaml ===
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
          image: your-registry/orders-api:latest   # <-- replace with your image repo
          ports:
            - containerPort: 8000
          env:
            - name: POSTGRES_HOST
              value: orders-db
            - name: POSTGRES_DB
              value: orders
            - name: POSTGRES_USER
              value: postgres
            - name: POSTGRES_PASSWORD
              value: postgres
            - name: INVENTORY_URL
              value: http://inventory-api:8000
          readinessProbe:
            httpGet:
              path: /docs
              port: 8000
            initialDelaySeconds: 5
            periodSeconds: 10
```

---

=== FILE: orders-api/k8s/service.yaml ===
```yaml
apiVersion: v1
kind: Service
metadata:
  name: orders-api
  labels:
    app: orders-api
spec:
  selector:
    app: orders-api
  ports:
    - protocol: TCP
      port: 80
      targetPort: 8000
  type: ClusterIP
```

---

=== FILE: inventory-api/app/database.py ===
```python
import os
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, create_async_engine
from sqlalchemy.orm import sessionmaker

POSTGRES_USER = os.getenv("POSTGRES_USER", "postgres")
POSTGRES_PASSWORD = os.getenv("POSTGRES_PASSWORD", "postgres")
POSTGRES_DB = os.getenv("POSTGRES_DB", "inventory")
POSTGRES_HOST = os.getenv("POSTGRES_HOST", "inventory-db")
POSTGRES_PORT = os.getenv("POSTGRES_PORT", "5432")

DATABASE_URL = (
    f"postgresql+asyncpg://{POSTGRES_USER}:{POSTGRES_PASSWORD}"
    f"@{POSTGRES_HOST}:{POSTGRES_PORT}/{POSTGRES_DB}"
)

engine: AsyncEngine = create_async_engine(DATABASE_URL, echo=False, future=True)

AsyncSessionLocal = sessionmaker(
    bind=engine, class_=AsyncSession, expire_on_commit=False
)

async def get_db() -> AsyncSession:
    async with AsyncSessionLocal() as session:
        yield session
```

---

=== FILE: inventory-api/app/models.py ===
```python
from sqlalchemy import Column, Integer, String
from sqlalchemy.orm import declarative_base

Base = declarative_base()

class Item(Base):
    __tablename__ = "items"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String, nullable=False)
    quantity = Column(Integer, default=0, nullable=False)
```

---

=== FILE: inventory-api/app/schemas.py ===
```python
from pydantic import BaseModel, PositiveInt, conint

class ItemCreate(BaseModel):
    name: str
    quantity: conint(ge=0) = 0

class ItemRead(BaseModel):
    id: int
    name: str
    quantity: int

    class Config:
        orm_mode = True

class StockAdjustment(BaseModel):
    delta: int  # can be positive (restock) or negative (reserve)
```

---

=== FILE: inventory-api/app/main.py ===
```python
from fastapi import FastAPI, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession
from . import models, schemas, database

app = FastAPI(title="Inventory API")

@app.on_event("startup")
async def on_startup():
    async with database.engine.begin() as conn:
        await conn.run_sync(models.Base.metadata.create_all)

@app.post("/items", response_model=schemas.ItemRead, status_code=status.HTTP_201_CREATED)
async def create_item(
    item_in: schemas.ItemCreate,
    db: AsyncSession = Depends(database.get_db),
):
    new_item = models.Item(name=item_in.name, quantity=item_in.quantity)
    db.add(new_item)
    await db.commit()
    await db.refresh(new_item)
    return new_item

@app.get("/items/{item_id}", response_model=schemas.ItemRead)
async def read_item(
    item_id: int,
    db: AsyncSession = Depends(database.get_db),
):
    result = await db.get(models.Item, item_id)
    if not result:
        raise HTTPException(status_code=404, detail="Item not found")
    return result

@app.put("/items/{item_id}/adjust", response_model=schemas.ItemRead)
async def adjust_stock(
    item_id: int,
    adj: schemas.StockAdjustment,
    db: AsyncSession = Depends(database.get_db),
):
    item = await db.get(models.Item, item_id)
    if not item:
        raise HTTPException(status_code=404, detail="Item not found")
    new_quantity = item.quantity + adj.delta
    if new_quantity < 0:
        raise HTTPException(
            status_code=400,
            detail="Resulting stock cannot be negative",
        )
    item.quantity = new_quantity
    db.add(item)
    await db.commit()
    await db.refresh(item)
    return item
```

---

=== FILE: inventory-api/requirements.txt ===
```
fastapi
uvicorn[standard]
sqlalchemy[asyncio]
asyncpg
pydantic
```

---

=== FILE: inventory-api/Dockerfile ===
```dockerfile
# syntax=docker/dockerfile:1
FROM python:3.11-slim

RUN apt-get update && apt-get install -y --no-install-recommends gcc libpq