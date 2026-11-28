=== FILE: requirements.txt ===
```text
fastapi==0.104.1
uvicorn[standard]==0.24.0
psycopg2-binary==2.9.9
sqlalchemy==2.0.23
pydantic==2.5.2
httpx==0.25.2
```

=== FILE: orders-api/main.py ===
```python
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel
from sqlalchemy import create_engine, Column, Integer, String, Float
from sqlalchemy.orm import declarative_base, sessionmaker
import httpx
import os

app = FastAPI(title="Orders API")

DATABASE_URL = os.getenv("DATABASE_URL", "postgresql://postgres:postgres@localhost:5432/orders_db")
INVENTORY_API_URL = os.getenv("INVENTORY_API_URL", "http://inventory-api:8000")

engine = create_engine(DATABASE_URL)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()

class Order(Base):
    __tablename__ = "orders"
    id = Column(Integer, primary_key=True, index=True)
    item_id = Column(Integer, nullable=False)
    quantity = Column(Integer, nullable=False)
    status = Column(String, nullable=False, default="pending")

Base.metadata.create_all(bind=engine)

class OrderCreate(BaseModel):
    item_id: int
    quantity: int

class OrderResponse(BaseModel):
    id: int
    item_id: int
    quantity: int
    status: str

    class Config:
        from_attributes = True

@app.post("/orders", response_model=OrderResponse)
def create_order(order: OrderCreate):
    # Check inventory via HTTP call to inventory-api
    try:
        with httpx.Client() as client:
            response = client.get(f"{INVENTORY_API_URL}/inventory/{order.item_id}", timeout=5.0)
            if response.status_code != 200:
                raise HTTPException(status_code=503, detail="Inventory service unavailable")
            inventory_data = response.json()
            if inventory_data["quantity"] < order.quantity:
                raise HTTPException(status_code=400, detail="Insufficient inventory")
            
            # Reserve inventory
            reserve_response = client.post(
                f"{INVENTORY_API_URL}/inventory/{order.item_id}/reserve",
                json={"quantity": order.quantity},
                timeout=5.0
            )
            if reserve_response.status_code != 200:
                raise HTTPException(status_code=503, detail="Failed to reserve inventory")
    except httpx.RequestError:
        raise HTTPException(status_code=503, detail="Inventory service unreachable")

    # Persist order
    db = SessionLocal()
    try:
        db_order = Order(item_id=order.item_id, quantity=order.quantity, status="confirmed")
        db.add(db_order)
        db.commit()
        db.refresh(db_order)
        return db_order
    finally:
        db.close()

@app.get("/orders/{order_id}", response_model=OrderResponse)
def get_order(order_id: int):
    db = SessionLocal()
    try:
        order = db.query(Order).filter(Order.id == order_id).first()
        if not order:
            raise HTTPException(status_code=404, detail="Order not found")
        return order
    finally:
        db.close()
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

=== FILE: inventory-api/main.py ===
```python
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel
from sqlalchemy import create_engine, Column, Integer, String
from sqlalchemy.orm import declarative_base, sessionmaker
import os

app = FastAPI(title="Inventory API")

DATABASE_URL = os.getenv("DATABASE_URL", "postgresql://postgres:postgres@localhost:5432/inventory_db")

engine = create_engine(DATABASE_URL)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()

class InventoryItem(Base):
    __tablename__ = "inventory_items"
    id = Column(Integer, primary_key=True, index=True)
    name = Column(String, nullable=False)
    quantity = Column(Integer, nullable=False, default=0)

Base.metadata.create_all(bind=engine)

class InventoryResponse(BaseModel):
    id: int
    name: str
    quantity: int

    class Config:
        from_attributes = True

class ReserveRequest(BaseModel):
    quantity: int

@app.get("/inventory/{item_id}", response_model=InventoryResponse)
def get_inventory(item_id: int):
    db = SessionLocal()
    try:
        item = db.query(InventoryItem).filter(InventoryItem.id == item_id).first()
        if not item:
            raise HTTPException(status_code=404, detail="Item not found")
        return item
    finally:
        db.close()

@app.post("/inventory/{item_id}/reserve")
def reserve_inventory(item_id: int, reserve: ReserveRequest):
    db = SessionLocal()
    try:
        item = db.query(InventoryItem).filter(InventoryItem.id == item_id).first()
        if not item:
            raise HTTPException(status_code=404, detail="Item not found")
        if item.quantity < reserve.quantity:
            raise HTTPException(status_code=400, detail="Insufficient inventory")
        item.quantity -= reserve.quantity
        db.commit()
        db.refresh(item)
        return {"status": "reserved", "remaining": item.quantity}
    finally:
        db.close()

@app.post("/inventory")
def create_inventory_item(item: InventoryResponse):
    db = SessionLocal()
    try:
        db_item = InventoryItem(id=item.id, name=item.name, quantity=item.quantity)
        db.add(db_item)
        db.commit()
        db.refresh(db_item)
        return db_item
    finally:
        db.close()
```

=== FILE: inventory-api/Dockerfile ===
```dockerfile
FROM python:3.11-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

EXPOSE 8000

CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]
```

=== FILE: k8s/orders-api-deployment.yaml ===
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
          image: orders-api:latest
          ports:
            - containerPort: 8000
          env:
            - name: DATABASE_URL
              valueFrom:
                secretKeyRef:
                  name: orders-db-secret
                  key: database-url
            - name: INVENTORY_API_URL
              value: "http://inventory-api:8000"
          resources:
            requests:
              memory: "128Mi"
              cpu: "100m"
            limits:
              memory: "256Mi"
              cpu: "500m"
```

=== FILE: k8s/orders-api-service.yaml ===
```yaml
apiVersion: v1
kind: Service
metadata:
  name: orders-api
spec:
  selector:
    app: orders-api
  ports:
    - protocol: TCP
      port: 80
      targetPort: 8000
  type: ClusterIP
```

=== FILE: k8s/inventory-api-deployment.yaml ===
```yaml
apiVersion: apps/v1
kind: Deployment
metadata:
  name: inventory-api
  labels:
    app: inventory-api
spec:
  replicas: 2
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
          image: inventory-api:latest
          ports:
            - containerPort: 8000
          env:
            - name: DATABASE_URL
              valueFrom:
                secretKeyRef:
                  name: inventory-db-secret
                  key: database-url
          resources:
            requests:
              memory: "128Mi"
              cpu: "100m"
            limits:
              memory: "256Mi"
              cpu: "500