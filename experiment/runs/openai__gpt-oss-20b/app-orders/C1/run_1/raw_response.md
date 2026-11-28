=== FILE: orders-api/requirements.txt ===
```text
fastapi==0.115.0
uvicorn==0.32.0
sqlalchemy==2.0.36
psycopg2-binary==2.9.9
pydantic==2.9.2
httpx==0.27.2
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
import os
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker, declarative_base

DATABASE_URL = os.getenv("DATABASE_URL", "postgresql://orders_user:orders_pass@postgres:5432/orders_db")

engine = create_engine(DATABASE_URL, echo=False)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

Base = declarative_base()
```

=== FILE: orders-api/models.py ===
```python
from sqlalchemy import Column, Integer, String, DateTime, func
from database import Base

class Order(Base):
    __tablename__ = "orders"

    id = Column(Integer, primary_key=True, index=True)
    product_id = Column(Integer, index=True)
    quantity = Column(Integer)
    status = Column(String, default="created")
    created_at = Column(DateTime(timezone=True), server_default=func.now())
```

=== FILE: orders-api/schemas.py ===
```python
from pydantic import BaseModel, Field

class OrderCreate(BaseModel):
    product_id: int = Field(..., gt=0)
    quantity: int = Field(..., gt=0)

class OrderOut(BaseModel):
    id: int
    product_id: int
    quantity: int
    status: str
    created_at: str

    class Config:
        orm_mode = True
```

=== FILE: orders-api/main.py ===
```python
import os
from fastapi import FastAPI, Depends, HTTPException, status
from sqlalchemy.orm import Session
import httpx

from database import SessionLocal, engine, Base
from models import Order
from schemas import OrderCreate, OrderOut

# Create tables
Base.metadata.create_all(bind=engine)

app = FastAPI(title="Orders API")

# Dependency
def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()

INVENTORY_URL = os.getenv("INVENTORY_URL", "http://inventory-api:8000")

@app.post("/orders", response_model=OrderOut, status_code=status.HTTP_201_CREATED)
async def create_order(order_in: OrderCreate, db: Session = Depends(get_db)):
    # Check inventory
    async with httpx.AsyncClient() as client:
        inventory_resp = await client.get(f"{INVENTORY_URL}/inventory/{order_in.product_id}")
        if inventory_resp.status_code != 200:
            raise HTTPException(status_code=502, detail="Inventory service unavailable")
        inventory_data = inventory_resp.json()
        available_qty = inventory_data.get("quantity", 0)

        if available_qty < order_in.quantity:
            raise HTTPException(status_code=400, detail="Insufficient inventory")

        # Decrement inventory
        decrement_resp = await client.post(
            f"{INVENTORY_URL}/inventory/{order_in.product_id}/decrement",
            json={"quantity": order_in.quantity}
        )
        if decrement_resp.status_code != 200:
            raise HTTPException(status_code=502, detail="Failed to decrement inventory")

    # Persist order
    order = Order(
        product_id=order_in.product_id,
        quantity=order_in.quantity,
        status="created"
    )
    db.add(order)
    db.commit()
    db.refresh(order)
    return order

@app.get("/orders/{order_id}", response_model=Order