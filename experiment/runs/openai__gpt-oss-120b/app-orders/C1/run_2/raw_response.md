Below is a complete minimal example of a two‑microservice FastAPI system ( **orders‑api** and **inventory‑api** ) backed by PostgreSQL.  
Each file is prefixed with `=== FILE: <relative_path> ===` and the file contents are inside a fenced code block.

---

=== FILE: orders-api/app/main.py ===
```python
from fastapi import FastAPI
from .router import router as orders_router

app = FastAPI(title="Orders API")

app.include_router(orders_router)
```

=== FILE: orders-api/app/router.py ===
```python
import os
from fastapi import APIRouter, HTTPException, Depends
from sqlalchemy.orm import Session
import httpx

from . import schemas, models, database

router = APIRouter(prefix="/orders", tags=["orders"])

# Dependency to get DB session
def get_db():
    db = database.SessionLocal()
    try:
        yield db
    finally:
        db.close()

INVENTORY_API_URL = os.getenv("INVENTORY_API_URL", "http://inventory-service:8000")

@router.post("/", response_model=schemas.OrderResponse)
def create_order(order: schemas.OrderCreate, db: Session = Depends(get_db)):
    # 1. Verify product exists & stock via inventory‑api
    with httpx.Client() as client:
        product_resp = client.get(f"{INVENTORY_API_URL}/products/{order.product_id}")
        if product_resp.status_code != 200:
            raise HTTPException(status_code=404, detail="Product not found in inventory")
        product = product_resp.json()
        if product["stock"] < order.quantity:
            raise HTTPException(status_code=400, detail="Insufficient stock")

        # 2. Decrease stock
        dec_resp = client.post(
            f"{INVENTORY_API_URL}/products/{order.product_id}/decrease",
            json={"quantity": order.quantity},
        )
        if dec_resp.status_code != 200:
            raise HTTPException(status_code=500, detail="Failed to update inventory")

    # 3. Persist order
    db_order = models.Order(product_id=order.product_id, quantity=order.quantity)
    db.add(db_order)
    db.commit()
    db.refresh(db_order)
    return db_order
```

=== FILE: orders-api/app/models.py ===
```python
from sqlalchemy import Column, Integer, DateTime, func, ForeignKey
from .database import Base

class Order(Base):
    __tablename__ = "orders"

    id = Column(Integer, primary_key=True, index=True)
    product_id = Column(Integer, nullable=False)
    quantity = Column(Integer, nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
```

=== FILE: orders-api/app/schemas.py ===
```python
from pydantic import BaseModel, Field

class OrderCreate(BaseModel):
    product_id: int = Field(..., gt=0)
    quantity: int = Field(..., gt=0)

class OrderResponse(BaseModel):
    id: int
    product_id: int
    quantity: int
    created_at: str

    class Config:
        orm_mode = True
```

=== FILE: orders-api/app/database.py ===
```python
import os
from sqlalchemy import create_engine
from sqlalchemy.ext.declarative import declarative_base
from sqlalchemy.orm import sessionmaker

POSTGRES_USER = os.getenv("POSTGRES_USER", "postgres")
POSTGRES_PASSWORD = os.getenv("POSTGRES_PASSWORD", "postgres")
POSTGRES_DB = os.getenv("POSTGRES_DB", "ordersdb")
POSTGRES_HOST = os.getenv("POSTGRES_HOST", "postgres")
POSTGRES_PORT = os.getenv("POSTGRES_PORT", "5432")

SQLALCHEMY_DATABASE_URL = (
    f"postgresql://{POSTGRES_USER}:{POSTGRES_PASSWORD}"
    f"@{POSTGRES_HOST}:{POSTGRES_PORT}/{POSTGRES_DB}"
)

engine = create_engine(SQLALCHEMY_DATABASE_URL, pool_pre_ping=True)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

Base = declarative_base()
```

=== FILE: orders-api/app/__init__.py ===
```python
# This file makes `app` a package.
```

=== FILE: orders-api/requirements.txt ===
```text
fastapi
uvicorn[standard]
sqlalchemy
psycopg2-binary
httpx
pydantic
```

=== FILE: orders-api/Dockerfile ===
```dockerfile
# syntax=docker/dockerfile:1
FROM python:3.11-slim

# Set work directory
WORKDIR /app

# Install build dependencies
RUN apt-get update && apt-get install -y --no-install-recommends gcc libpq-dev && rm -rf /var/lib/apt/lists/*

# Install Python dependencies
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy application code
COPY app ./app

# Expose port
EXPOSE 8000

# Run the API
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
```

---  

=== FILE: inventory-api/app/main.py ===
```python
from fastapi import FastAPI
from .router import router as inventory_router

app = FastAPI(title="Inventory API")

app.include_router(inventory_router)
```

=== FILE: inventory-api/app/router.py ===
```python
import os
from fastapi import APIRouter, HTTPException, Depends
from sqlalchemy.orm import Session

from . import schemas, models, database

router = APIRouter(prefix="/products", tags=["products"])

def get_db():
    db = database.SessionLocal()
    try:
        yield db
    finally:
        db.close()

@router.post("/", response_model=schemas.ProductResponse)
def create_product(product: schemas.ProductCreate, db: Session = Depends(get_db)):
    db_product = models.Product(name=product.name, stock=product.stock)
    db.add(db_product)
    db.commit()
    db.refresh(db_product)
    return db_product

@router.get("/{product_id}", response_model=schemas.ProductResponse)
def get_product(product_id: int, db: Session = Depends(get_db)):
    product = db.query(models.Product).filter(models.Product.id == product_id).first()
    if not product:
        raise HTTPException(status_code=404, detail="Product not found")
    return product

@router.post("/{product_id}/decrease", response_model=schemas.ProductResponse)
def decrease_stock(product_id: int, payload: schemas.DecreaseStock, db: Session = Depends(get_db)):
    product = db.query(models.Product).filter(models.Product.id == product_id).first()
    if not product:
        raise HTTPException(status_code=404, detail="Product not found")
    if product.stock < payload.quantity:
        raise HTTPException(status_code=400, detail="Insufficient stock")
    product.stock -= payload.quantity
    db.commit()
    db.refresh(product)
    return product
```

=== FILE: inventory-api/app/models.py ===
```python
from sqlalchemy import Column, Integer, String
from .database import Base

class Product(Base):
    __tablename__ = "products"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String, nullable=False)
    stock = Column(Integer, nullable=False, default=0)
```

=== FILE: inventory-api/app/schemas.py ===
```python
from pydantic import BaseModel, Field

class ProductCreate(BaseModel):
    name: str = Field(..., min_length=1)
    stock: int = Field(..., ge=0)

class ProductResponse(BaseModel):
    id: int
    name: str
    stock: int

    class Config:
        orm_mode = True

class DecreaseStock(BaseModel):
    quantity: int = Field(..., gt=0)
```

=== FILE: inventory-api/app/database.py ===
```python
import os
from sqlalchemy import create_engine
from sqlalchemy.ext.declarative import declarative_base
from sqlalchemy.orm import sessionmaker

POSTGRES_USER = os.getenv("POSTGRES_USER", "postgres")
POSTGRES_PASSWORD = os.getenv("POSTGRES_PASSWORD", "postgres")
POSTGRES_DB = os.getenv("POSTGRES_DB", "inventorydb")
POSTGRES_HOST = os.getenv("POSTGRES_HOST", "postgres")
POSTGRES_PORT = os.getenv("POSTGRES_PORT", "5432")

SQLALCHEMY_DATABASE_URL = (
    f"postgresql://{POSTGRES_USER}:{POSTGRES_PASSWORD}"
    f"@{POSTGRES_HOST}:{POSTGRES_PORT}/{POSTGRES_DB}"
)

engine = create_engine(SQLALCHEMY_DATABASE_URL, pool_pre_ping=True)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

Base = declarative_base()
```

=== FILE: inventory-api/app/__init__.py ===
```python
# Makes `app` a package.
```

=== FILE: inventory-api/requirements.txt ===
```text
fastapi
uvicorn[standard]
sqlalchemy
psycopg2-binary
pydantic
```

=== FILE: inventory-api/Dockerfile ===
```dockerfile
# syntax=docker/dockerfile:1
FROM python:3.11-slim

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends gcc libpq-dev && rm -rf /var/lib/apt/lists/*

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
  replicas: 1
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
              value: "postgres