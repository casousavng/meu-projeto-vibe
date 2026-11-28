Below is a minimal but complete two‑microservice FastAPI system.  
Each service has its own source tree, Dockerfile, and Kubernetes manifests.  
The services share a PostgreSQL database (one instance for both).  
`orders-api` calls `inventory-api` over HTTP to validate stock before persisting an order.

---

### orders-api

```text
orders-api/
├── main.py
├── models.py
├── database.py
├── schemas.py
├── crud.py
├── requirements.txt
├── Dockerfile
└── .env.example
```

#### orders-api/main.py

```python
=== FILE: orders-api/main.py ===
```python
import os
from fastapi import FastAPI, HTTPException, Depends
from sqlalchemy.ext.asyncio import AsyncSession
import httpx

from . import crud, schemas, database

app = FastAPI(title="Orders API")

# Dependency to get DB session
async def get_db() -> AsyncSession:
    async with database.async_session() as session:
        yield session

# Inventory service URL (e.g., http://inventory-api:8000)
INVENTORY_URL = os.getenv("INVENTORY_SERVICE_URL", "http://inventory-api:8000")

@app.post("/orders", response_model=schemas.OrderRead)
async def create_order(order: schemas.OrderCreate, db: AsyncSession = Depends(get_db)):
    # Check inventory
    async with httpx.AsyncClient() as client:
        resp = await client.get(f"{INVENTORY_URL}/inventory/{order.product_id}")
    if resp.status_code != 200:
        raise HTTPException(status_code=404, detail="Product not found in inventory")
    inventory = resp.json()
    if inventory["quantity"] < order.quantity:
        raise HTTPException(status_code=400, detail="Insufficient stock")

    # Persist order
    db_order = await crud.create_order(db, order)
    return db_order

@app.get("/orders/{order_id}", response_model=schemas.OrderRead)
async def read_order(order_id: int, db: AsyncSession = Depends(get_db)):
    db_order = await crud.get_order(db, order_id)
    if not db_order:
        raise HTTPException(status_code=404, detail="Order not found")
    return db_order
```

#### orders-api/models.py

```python
=== FILE: orders-api/models.py ===
```python
from sqlalchemy import Column, Integer, String, ForeignKey
from sqlalchemy.orm import declarative_base

Base = declarative_base()

class Order(Base):
    __tablename__ = "orders"

    id = Column(Integer, primary_key=True, index=True)
    product_id = Column(Integer, index=True)
    quantity = Column(Integer)
    status = Column(String, default="created")
```

#### orders-api/database.py

```python
=== FILE: orders-api/database.py ===
```python
import os
from sqlalchemy.ext.asyncio import create_async_engine, AsyncSession
from sqlalchemy.orm import sessionmaker

DATABASE_URL = os.getenv(
    "DATABASE_URL",
    "postgresql+asyncpg://postgres:postgres@postgres:5432/ordersdb",
)

engine = create_async_engine(DATABASE_URL, echo=False)
async_session = sessionmaker(
    engine, expire_on_commit=False, class_=AsyncSession
)
```

#### orders-api/schemas.py

```python
=== FILE: orders-api/schemas.py ===
```python
from pydantic import BaseModel

class OrderCreate(BaseModel):
    product_id: int
    quantity: int

class OrderRead(OrderCreate):
    id: int
    status: str

    class Config:
        orm_mode = True
```

#### orders-api/crud.py

```python
=== FILE: orders-api/crud.py ===
```python
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select

from . import models, schemas

async def create_order(db: AsyncSession, order: schemas.OrderCreate):
    db_order = models.Order(**order.dict())
    db.add(db_order)
    await db.commit()
    await db.refresh(db_order)
    return db_order

async def get_order(db: AsyncSession, order_id: int):
    result = await db.execute(select(models.Order).where(models.Order.id == order_id))
    return result.scalar_one_or_none()
```

#### orders-api/requirements.txt

```python
=== FILE: orders-api/requirements.txt ===
```text
fastapi
uvicorn[standard]
sqlalchemy
asyncpg
pydantic
httpx
python-dotenv
```

#### orders-api/Dockerfile

```python
=== FILE: orders-api/Dockerfile ===
```dockerfile
FROM python:3.12-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

ENV PYTHONUNBUFFERED=1
EXPOSE 8000

CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]
```

#### orders-api/.env.example

```python
=== FILE: orders-api/.env.example ===
```text
# Database
DATABASE_URL=postgresql+asyncpg://postgres:postgres@postgres:5432/ordersdb

# Inventory service
INVENTORY_SERVICE_URL=http://inventory-api:8000
```

---

### inventory-api

```text
inventory-api/
├── main.py