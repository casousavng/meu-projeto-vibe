Below is a minimal but complete two‑microservice FastAPI stack that satisfies the requirements.  
Each service is backed by PostgreSQL, `orders-api` calls `inventory-api` over HTTP, and the whole system can be deployed to Kubernetes with the provided manifests.

---

### orders‑api

```
orders-api/
├── app/
│   ├── __init__.py
│   ├── main.py
│   ├── database.py
│   ├── models.py
│   ├── schemas.py
│   ├── crud.py
│   └── routers/
│       └── orders.py
├── requirements.txt
└── Dockerfile
```

#### === FILE: orders-api/app/main.py ===
```python
from fastapi import FastAPI, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession
from app.routers import orders
from app.database import get_session, engine, Base

app = FastAPI(title="Orders API")

# Create tables on startup
@app.on_event("startup")
async def startup():
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

app.include_router(orders.router, prefix="/orders", tags=["orders"])
```

#### === FILE: orders-api/app/database.py ===
```python
import os
from sqlalchemy.ext.asyncio import create_async_engine, AsyncSession
from sqlalchemy.orm import sessionmaker

DATABASE_URL = os.getenv("DATABASE_URL", "postgresql+asyncpg://postgres:postgres@postgres:5432/orders_db")

engine = create_async_engine(DATABASE_URL, echo=False)
AsyncSessionLocal = sessionmaker(
    bind=engine, class_=AsyncSession, expire_on_commit=False
)

async def get_session() -> AsyncSession:
    async with AsyncSessionLocal() as session:
        yield session
```

#### === FILE: orders-api/app/models.py ===
```python
from sqlalchemy import Column, Integer, String, ForeignKey
from sqlalchemy.orm import relationship
from app.database import Base

class Order(Base):
    __tablename__ = "orders"

    id = Column(Integer, primary_key=True, index=True)
    item_id = Column(Integer, index=True)
    quantity = Column(Integer)
    status = Column(String, default="pending")  # pending, completed, failed
```

#### === FILE: orders-api/app/schemas.py ===
```python
from pydantic import BaseModel, Field

class OrderCreate(BaseModel):
    item_id: int
    quantity: int = Field(gt=0)

class OrderResponse(BaseModel):
    id: int
    item_id: int
    quantity: int
    status: str

    class Config:
        orm_mode = True
```

#### === FILE: orders-api/app/crud.py ===
```python
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select
from app import models, schemas

async def create_order(db: AsyncSession, order_in: schemas.OrderCreate):
    order = models.Order(**order_in.dict())
    db.add(order)
    await db.commit()
    await db.refresh(order)
    return order

async def get_order(db: AsyncSession, order_id: int):
    result = await db.execute(select(models.Order).where(models.Order.id == order_id))
    return result.scalar_one_or_none()
```

#### === FILE: orders-api/app/routers/orders.py ===
```python
import httpx
import os
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession
from app import crud, schemas
from app.database import get_session

router = APIRouter()

INVENTORY_API_URL = os.getenv("INVENTORY_API_URL", "http://inventory-api:8000")

@router.post("/", response_model=schemas.OrderResponse)
async def create_order(order_in: schemas.OrderCreate, db: AsyncSession = Depends(get_session)):
    # Check inventory
    async with httpx.AsyncClient() as client:
        resp = await client.get(f"{INVENTORY_API_URL}/inventory/{order_in.item_id}")
        if resp.status_code != 200:
            raise HTTPException(status_code=404, detail="Item not found in inventory")
        inventory = resp.json()
        if inventory["quantity"] < order_in.quantity:
            raise HTTPException(status_code=400, detail="Insufficient stock")

        # Reserve stock
        reserve_resp = await client.post(
            f"{INVENTORY_API_URL}/inventory/{order_in.item_id}/reserve",
            json={"quantity": order_in.quantity},
        )
        if reserve_resp.status_code != 200:
            raise HTTPException(status_code=reserve_resp.status_code, detail=reserve_resp.text)

    # Persist order
    order = await crud.create_order(db, order_in)
    order.status = "completed"
    await db.commit()
    await db.refresh(order)
    return order
```

#### === FILE: orders-api/requirements.txt ===
```
fastapi
uvicorn[standard]
sqlalchemy[asyncio]
asyncpg
pydantic
httpx
```

#### === FILE: orders-api/Dockerfile ===
```dockerfile
FROM python:3.11-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
```

---

### inventory‑api

```
inventory-api/
├── app/
│   ├── __init__.py
│   ├── main.py
│   ├── database.py
│   ├── models.py
│   ├── schemas.py
│   ├── crud.py
│   └── routers/
│       └── inventory.py
├── requirements.txt
└── Dockerfile
```

#### === FILE: inventory-api/app/main.py ===
```python
from fastapi import FastAPI, Depends
from sqlalchemy.ext.asyncio import AsyncSession
from app.routers import inventory
from app.database import get_session, engine, Base

app = FastAPI(title="Inventory API")

@app.on_event("startup")
async def startup():
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

app.include_router(inventory.router, prefix="/inventory", tags=["inventory"])
```

#### === FILE: inventory-api/app/database.py ===
```python
import os
from sqlalchemy.ext.asyncio import create_async_engine, AsyncSession
from sqlalchemy.orm import sessionmaker

DATABASE_URL = os.getenv("DATABASE_URL", "postgresql+asyncpg://postgres:postgres@postgres:5432/inventory_db")

engine = create_async_engine(DATABASE_URL, echo=False)
AsyncSessionLocal = sessionmaker(
    bind=engine, class_=AsyncSession, expire_on_commit=False
)

async