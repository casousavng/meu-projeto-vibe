Below is a complete minimal example of a two‑microservice FastAPI system ( **orders‑api** and **inventory‑api** ) backed by PostgreSQL.  
Each file is clearly delimited with a header line `=== FILE: <relative_path> ===` followed by a fenced code block.

---

=== FILE: orders-api/app/database.py ===
```python
# orders-api/app/database.py
import os
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker, declarative_base

DATABASE_URL = os.getenv(
    "DATABASE_URL",
    "postgresql://postgres:postgres@orders-db:5432/orders"
)

engine = create_engine(DATABASE_URL, pool_pre_ping=True)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

Base = declarative_base()
```

---

=== FILE: orders-api/app/models.py ===
```python
# orders-api/app/models.py
from sqlalchemy import Column, Integer, String, ForeignKey
from .database import Base

class Order(Base):
    __tablename__ = "orders"

    id = Column(Integer, primary_key=True, index=True)
    item_id = Column(Integer, nullable=False)
    quantity = Column(Integer, nullable=False)
    status = Column(String, default="created")  # e.g. created, reserved, failed
```

---

=== FILE: orders-api/app/schemas.py ===
```python
# orders-api/app/schemas.py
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

=== FILE: orders-api/app/crud.py ===
```python
# orders-api/app/crud.py
from sqlalchemy.orm import Session
from . import models, schemas

def create_order(db: Session, order_in: schemas.OrderCreate, status: str) -> models.Order:
    db_order = models.Order(
        item_id=order_in.item_id,
        quantity=order_in.quantity,
        status=status,
    )
    db.add(db_order)
    db.commit()
    db.refresh(db_order)
    return db_order
```

---

=== FILE: orders-api/app/main.py ===
```python
# orders-api/app/main.py
import os
import httpx
from fastapi import FastAPI, Depends, HTTPException, status
from sqlalchemy.orm import Session

from . import models, schemas, crud, database

# Create DB tables (run on startup)
models.Base.metadata.create_all(bind=database.engine)

app = FastAPI(title="Orders API")

# Dependency
def get_db():
    db = database.SessionLocal()
    try:
        yield db
    finally:
        db.close()

# Inventory service URL (e.g. http://inventory-api:80)
INVENTORY_API_URL = os.getenv("INVENTORY_API_URL", "http://inventory-api")

@app.post("/orders", response_model=schemas.OrderRead, status_code=status.HTTP_201_CREATED)
def create_order(order_in: schemas.OrderCreate, db: Session = Depends(get_db)):
    """
    1. Call inventory‑api to reserve stock.
    2. If reservation succeeds, persist the order with status "reserved".
    3. If reservation fails, persist with status "failed" and raise 400.
    """
    reserve_payload = {"item_id": order_in.item_id, "quantity": order_in.quantity}
    try:
        resp = httpx.post(f"{INVENTORY_API_URL}/reserve", json=reserve_payload, timeout=5.0)
        resp.raise_for_status()
    except httpx.HTTPStatusError as exc:
        # Inventory responded with 4xx/5xx → order fails
        crud.create_order(db, order_in, status="failed")
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Inventory reservation failed: {exc.response.text}",
        )
    except httpx.RequestError as exc:
        # Network problem
        crud.create_order(db, order_in, status="failed")
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Could not reach inventory service: {exc}",
        )

    # Reservation succeeded
    order = crud.create_order(db, order_in, status="reserved")
    return order
```

---

=== FILE: orders-api/requirements.txt ===
```text
fastapi==0.110.*
uvicorn[standard]==0.29.*
SQLAlchemy==2.0.*
psycopg2-binary==2.9.*
pydantic==2.6.*
httpx==0.27.*
```

---

=== FILE: orders-api/Dockerfile ===
```dockerfile
# orders-api/Dockerfile
FROM python:3.11-slim

# Install OS dependencies (psycopg2 needs gcc & libpq-dev)
RUN apt-get update && apt-get install -y --no-install-recommends gcc libpq-dev && \
    rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Install Python dependencies
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy application code
COPY app ./app

EXPOSE 80
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "80"]
```

---

=== FILE: orders-api/k8s/deployment.yaml ===
```yaml
# orders-api/k8s/deployment.yaml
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
          image: yourrepo/orders-api:latest   # <-- replace with your registry
          ports:
            - containerPort: 80
          env:
            - name: DATABASE_URL
              value: "postgresql://postgres:postgres@orders-db:5432/orders"
            - name: INVENTORY_API_URL
              value: "http://inventory-api"
          readinessProbe:
            httpGet:
              path: /docs
              port: 80
            initialDelaySeconds: 5
            periodSeconds: 10
```

---

=== FILE: orders-api/k8s/service.yaml ===
```yaml
# orders-api/k8s/service.yaml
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
      targetPort: 80
  type: ClusterIP
```

---

=== FILE: inventory-api/app/database.py ===
```python
# inventory-api/app/database.py
import os
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker, declarative_base

DATABASE_URL = os.getenv(
    "DATABASE_URL",
    "postgresql://postgres:postgres@inventory-db:5432/inventory"
)

engine = create_engine(DATABASE_URL, pool_pre_ping=True)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

Base = declarative_base()
```

---

=== FILE: inventory-api/app/models.py ===
```python
# inventory-api/app/models.py
from sqlalchemy import Column, Integer, String
from .database import Base

class Item(Base):
    __tablename__ = "items"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String, nullable=False)
    quantity = Column(Integer, nullable=False, default=0)
```

---

=== FILE: inventory-api/app/schemas.py ===
```python
# inventory-api/app/schemas.py
from pydantic import BaseModel, PositiveInt

class ItemRead(BaseModel):
    id: int
    name: str
    quantity: int

    class Config:
        orm_mode = True

class ReserveRequest(BaseModel):
    item_id: PositiveInt
    quantity: PositiveInt
```

---

=== FILE: inventory-api/app/crud.py ===
```python
# inventory-api/app/crud.py
from sqlalchemy.orm import Session
from . import models, schemas

def get_item(db: Session, item_id: int):
    return db.query(models.Item).filter(models.Item.id == item_id).first()

def reserve_stock(db: Session, item_id: int, qty: int) -> bool:
    """Return True if reservation succeeded, False otherwise."""
    item = get_item(db, item_id)
    if item is None or item.quantity < qty:
        return False
    item.quantity -= qty
    db.commit()
    return True
```

---

=== FILE: inventory-api/app/main.py ===
```python
# inventory-api/app/main.py
from fastapi import FastAPI, HTTPException, Depends, status
from sqlalchemy.orm import Session

from . import models, schemas, crud, database

# Create tables on startup (for demo purposes)
models.Base.metadata.create_all(bind=database.engine)

app = FastAPI(title="Inventory API")

def get_db():
    db = database.SessionLocal()
    try:
        yield db
    finally:
        db.close()

@app.get("/items/{item_id}", response_model=schemas.ItemRead)
def read_item(item_id: int, db: Session = Depends(get_db)):
    item = crud.get_item(db, item_id)
    if not item:
        raise HTTPException(status_code=404, detail="Item not found")
    return item

@app.post("/reserve", status_code=status.HTTP_200_OK)
def reserve_stock(payload: schemas.ReserveRequest, db: Session = Depends(get_db)):
    """
    Decrease the quantity of the requested item.
    Returns 200 on success, 400 if insufficient stock or item missing.
    """
    success = crud.reserve_stock(db, payload.item_id, payload.quantity)
    if not success:
        raise HTTPException(
            status_code=400,
            detail="Insufficient stock or item does not exist",
        )
    return {"detail": "Stock reserved"}
```

---

=== FILE: inventory-api/requirements.txt ===
```text
fastapi==0.110.*
uvicorn[standard]==0.29.*
SQLAlchemy==2.0.*
psycopg2-binary==2.9.*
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

EXPOSE 80
CMD ["uvicorn", "app.main:app", "--host", "