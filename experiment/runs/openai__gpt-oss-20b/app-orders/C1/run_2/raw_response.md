=== FILE: orders-api/requirements.txt ===
```txt
fastapi==0.111.0
uvicorn==0.30.1
sqlalchemy==2.0.30
asyncpg==0.29.0
pydantic==2.7.4
httpx==0.27.0
alembic==1.13.1
```

=== FILE: orders-api/database.py ===
```python
from sqlalchemy.ext.asyncio import create_async_engine, AsyncSession
from sqlalchemy.orm import sessionmaker
import os

DATABASE_URL = os.getenv(
    "POSTGRES_URL",
    "postgresql+asyncpg://orders_user:orders_pass@postgres-orders:5432/orders_db",
)

engine = create_async_engine(DATABASE_URL, echo=False)
AsyncSessionLocal = sessionmaker(
    bind=engine, class_=AsyncSession, expire_on_commit=False
)

async def get_db():
    async with AsyncSessionLocal() as session:
        yield session
```

=== FILE: orders-api/models.py ===
```python
from sqlalchemy import Column, Integer, String, ForeignKey, DateTime, func
from sqlalchemy.orm import relationship
from sqlalchemy.ext.declarative import declarative_base

Base = declarative_base()

class Order(Base):
    __tablename__ = "orders"

    id = Column(Integer, primary_key=True, index=True)
    customer_name = Column(String, nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now())

    items = relationship("OrderItem", back_populates="order", cascade="all, delete-orphan")

class OrderItem(Base):
    __tablename__ = "order_items"

    id = Column(Integer, primary_key=True, index=True)
    order_id = Column(Integer, ForeignKey("orders.id"), nullable=False)
    item_id = Column(Integer, nullable=False)
    quantity = Column(Integer, nullable=False)

    order = relationship("Order", back_populates="items")
```

=== FILE: orders-api/schemas.py ===
```python
from pydantic import BaseModel, Field
from typing import List

class OrderItemCreate(BaseModel):
    item_id: int = Field(..., gt=0)
    quantity: int = Field(..., gt=0)

class OrderCreate(BaseModel):
    customer_name: str
    items: List[OrderItemCreate]

class OrderItemOut(BaseModel):
    id: int
    item_id: int
    quantity: int

    class Config:
        orm_mode = True

class OrderOut(BaseModel):
    id: int
    customer_name: str
    created_at: str
    items: List[OrderItemOut]

    class Config:
        orm_mode = True
```

=== FILE: orders-api/crud.py ===
```python
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select
from . import models, schemas

async def create_order(db: AsyncSession, order_in: schemas.OrderCreate):
    order = models.Order(customer_name=order_in.customer_name)
    db.add(order)
    await db.flush()  # get order.id

    for item in order_in.items:
        order_item = models.OrderItem(
            order_id=order.id,
            item_id=item.item_id,
            quantity=item.quantity,
        )
        db.add(order_item)

    await db.commit()
    await db.refresh(order)
    return order

async def get_order(db: AsyncSession, order_id: int):
    result = await db.execute(select(models.Order).where(models.Order.id == order_id))
    return result.scalar_one_or_none()
```

=== FILE: orders-api/main.py ===
```python
import os
import httpx
from fastapi import FastAPI, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession
from . import models, schemas, crud, database

app = FastAPI(title="Orders API")

# Dependency
async def get_db():
    async for db in database.get_db():
        yield db

# Inventory service URL
INVENTORY_URL = os.getenv("INVENTORY_URL", "http://inventory-api:8000")

@app.on_event("startup")
async def startup():
    # Create tables
    async with database.engine.begin() as conn:
        await conn.run_sync(models.Base.metadata.create_all)

@app.post("/orders", response_model=schemas.OrderOut, status_code=status.HTTP_201_CREATED)
async def create_order(order_in: schemas.OrderCreate, db: AsyncSession = Depends(get_db)):
    # Validate inventory
    async with httpx.AsyncClient() as client:
        for item in order_in.items:
            # Check stock
            resp = await client.get(f"{INVENTORY_URL}/inventory/{item.item_id}")
            if resp.status_code != 200:
                raise HTTPException(status_code=404, detail=f"Item {item.item_id} not found")
            data = resp.json()
            if data["quantity"] < item.quantity:
                raise HTTPException(status_code=400, detail=f"Insufficient stock for item {item.item_id}")

            # Reserve stock
            reserve_resp = await client.post(
                f"{INVENTORY_URL}/inventory/{item.item_id}/reserve",
                json={"quantity": item.quantity},
            )
            if reserve_resp.status_code != 200:
                raise HTTPException(status_code=reserve_resp.status_code, detail=reserve_resp.text)

    # Persist order
    order = await crud.create_order(db, order_in)
    return order

@app.get("/orders/{order_id}", response_model=schemas.OrderOut)
async def read_order(order_id: int, db: AsyncSession = Depends(get_db)):
    order = await crud.get_order(db, order_id)
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")
    return order
```

=== FILE: orders-api/Dockerfile