Below is a minimal but complete two‑microservice architecture.  
Each service is a FastAPI app backed by PostgreSQL, the **orders‑api** calls the **inventory‑api** over HTTP, and all components are containerised and ready for Kubernetes deployment.

```
.
├── orders-api
│   ├── main.py
│   ├── models.py
│   ├── schemas.py
│   ├── database.py
│   ├── requirements.txt
│   └── Dockerfile
├── inventory-api
│   ├── main.py
│   ├── models.py
│   ├── schemas.py
│   ├── database.py
│   ├── requirements.txt
│   └── Dockerfile
└── k8s
    ├── namespace.yaml
    ├── postgres-deployment.yaml
    ├── postgres-service.yaml
    ├── postgres-pvc.yaml
    ├── configmap.yaml
    ├── secret.yaml
    ├── orders-api-deployment.yaml
    ├── orders-api-service.yaml
    ├── inventory-api-deployment.yaml
    └── inventory-api-service.yaml
```

---

=== FILE: orders-api/main.py ===
```python
from fastapi import FastAPI, Depends, HTTPException, status
from sqlalchemy.orm import Session
import httpx
import os

from .database import SessionLocal, engine
from . import models, schemas

models.Base.metadata.create_all(bind=engine)

app = FastAPI(title="Orders API")

# Dependency
def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()

INVENTORY_API_URL = os.getenv("INVENTORY_API_URL", "http://inventory-api:8000")

@app.post("/orders", response_model=schemas.OrderOut, status_code=status.HTTP_201_CREATED)
def create_order(order: schemas.OrderCreate, db: Session = Depends(get_db)):
    # Check inventory
    async with httpx.AsyncClient() as client:
        resp = await client.get(f"{INVENTORY_API_URL}/inventory/{order.product_id}")
        if resp.status_code != 200:
            raise HTTPException(status_code=502, detail="Inventory service unavailable")
        inventory = resp.json()
        if inventory["quantity"] < order.quantity:
            raise HTTPException(status_code=400, detail="Insufficient inventory")

        # Reserve inventory
        reserve_resp = await client.post(
            f"{INVENTORY_API_URL}/inventory/reserve",
            json={"product_id": order.product_id, "quantity": order.quantity},
        )
        if reserve_resp.status_code != 200:
            raise HTTPException(status_code=502, detail="Failed to reserve inventory")

    # Persist order
    db_order = models.Order(
        product_id=order.product_id,
        quantity=order.quantity,
        status="created",
    )
    db.add(db_order)
    db.commit()
    db.refresh(db_order)
    return db_order
```

=== FILE: orders-api/models.py ===
```python
from sqlalchemy import Column, Integer, String, DateTime, func
from .database import Base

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

=== FILE: orders-api/database.py ===
```python
import os
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker, declarative_base

DB_URL = os.getenv("DB_URL", "postgresql://postgres:postgres@postgres:5432/orders_db")

engine = create_engine(DB_URL, pool_pre_ping=True)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()
```

=== FILE: orders-api/requirements.txt ===
```
fastapi
uvicorn[standard]
sqlalchemy
psycopg2-binary
httpx
pydantic
```

=== FILE: orders-api/Dockerfile ===
```dockerfile
FROM python:3.11-slim

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

EXPOSE 8000
CMD ["uvicorn", "orders_api.main:app", "--host", "0.0.0.0", "--port", "8000"]
```

---

=== FILE: inventory-api/main.py ===
```python
from fastapi import FastAPI, Depends, HTTPException, status
from sqlalchemy.orm import Session
import os

from .database import SessionLocal, engine
from . import models, schemas

models.Base.metadata.create_all(bind=engine)

app = FastAPI(title="Inventory API")

def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()

@app.get("/inventory/{product_id}", response_model=schemas.InventoryOut)
def get_inventory(product_id: int, db: Session = Depends(get_db