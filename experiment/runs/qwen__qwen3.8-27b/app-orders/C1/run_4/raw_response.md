=== FILE: requirements.txt ===
```text
fastapi==0.104.1
uvicorn[standard]==0.24.0
psycopg2-binary==2.9.9
sqlalchemy==2.0.23
pydantic==2.5.2
httpx==0.25.2
python-dotenv==1.0.0
```

=== FILE: orders-api/main.py ===
```python
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel
from sqlalchemy import create_engine, Column, Integer, String, Float, DateTime
from sqlalchemy.orm import sessionmaker, declarative_base
from datetime import datetime
import httpx
import os

app = FastAPI(title="Orders API")

# Database setup
DATABASE_URL = os.getenv("DATABASE_URL", "postgresql://postgres:postgres@localhost:5432/orders_db")
engine = create_engine(DATABASE_URL)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()

class Order(Base):
    __tablename__ = "orders"
    
    id = Column(Integer, primary_key=True, index=True)
    customer_name = Column(String, nullable=False)
    product_id = Column(Integer, nullable=False)
    quantity = Column(Integer, nullable=False)
    total_price = Column(Float, nullable=False)
    status = Column(String, default="pending")
    created_at = Column(DateTime, default=datetime.utcnow)

Base.metadata.create_all(bind=engine)

# Pydantic models
class OrderCreate(BaseModel):
    customer_name: str
    product_id: int
    quantity: int

class OrderResponse(BaseModel):
    id: int
    customer_name: str
    product_id: int
    quantity: int
    total_price: float
    status: str
    created_at: datetime

    class Config:
        from_attributes = True

# Inventory API URL
INVENTORY_API_URL = os.getenv("INVENTORY_API_URL", "http://inventory-api:8000")

@app.post("/orders", response_model=OrderResponse)
def create_order(order: OrderCreate):
    # Call inventory API to check stock and reserve
    try:
        with httpx.Client() as client:
            response = client.post(
                f"{INVENTORY_API_URL}/inventory/reserve",
                json={"product_id": order.product_id, "quantity": order.quantity}
            )
            if response.status_code != 200:
                raise HTTPException(status_code=400, detail="Failed to reserve inventory")
            
            inventory_data = response.json()
            price_per_unit = inventory_data.get("price", 0.0)
            
    except httpx.RequestError as e:
        raise HTTPException(status_code=503, detail=f"Inventory service unavailable: {str(e)}")
    
    total_price = price_per_unit * order.quantity
    
    # Persist order
    db = SessionLocal()
    try:
        db_order = Order(
            customer_name=order.customer_name,
            product_id=order.product_id,
            quantity=order.quantity,
            total_price=total_price,
            status="confirmed"
        )
        db.add(db_order)
        db.commit()
        db.refresh(db_order)
        return db_order
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=500, detail=f"Failed to create order: {str(e)}")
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

@app.get("/orders", response_model=list[OrderResponse])
def list_orders():
    db = SessionLocal()
    try:
        orders = db.query(Order).all()
        return orders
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
from sqlalchemy import create_engine, Column, Integer, String, Float
from sqlalchemy.orm import sessionmaker, declarative_base
import os

app = FastAPI(title="Inventory API")

# Database setup
DATABASE_URL = os.getenv("DATABASE_URL", "postgresql://postgres:postgres@localhost:5432/inventory_db")
engine = create_engine(DATABASE_URL)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()

class Product(Base):
    __tablename__ = "products"
    
    id = Column(Integer, primary_key=True, index=True)
    name = Column(String, nullable=False)
    price = Column(Float, nullable=False)
    stock = Column(Integer, nullable=False, default=0)

Base.metadata.create_all(bind=engine)

# Seed some initial data if table is empty
def seed_data():
    db = SessionLocal()
    try:
        if db.query(Product).count() == 0:
            products = [
                Product(id=1, name="Laptop", price=999.99, stock=10),
                Product(id=2, name="Mouse", price=29.99, stock=50),
                Product(id=3, name="Keyboard", price=79.99, stock=30),
            ]
            db.add_all(products)
            db.commit()
    finally:
        db.close()

seed_data()

# Pydantic models
class ReserveRequest(BaseModel):
    product_id: int
    quantity: int

class ReserveResponse(BaseModel):
    success: bool
    price: float
    remaining_stock: int

class ProductResponse(BaseModel):
    id: int
    name: str
    price: float
    stock: int

    class Config:
        from_attributes = True

@app.post("/inventory/reserve", response_model=ReserveResponse)
def reserve_stock(reserve: ReserveRequest):
    db = SessionLocal()
    try:
        product = db.query(Product).filter(Product.id == reserve.product_id).first()
        if not product:
            raise HTTPException(status_code=404, detail="Product not found")
        
        if product.stock < reserve.quantity:
            raise HTTPException(status_code=400, detail="Insufficient stock")
        
        # Decrement stock
        product.stock -= reserve.quantity
        db.commit()
        db.refresh(product)
        
        return ReserveResponse(
            success=True,
            price=product.price,
            remaining_stock=product.stock
        )
    except HTTPException:
        db.rollback()
        raise
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=500, detail=f"Failed to reserve stock: {str(e)}")
    finally:
        db.close()

@app.get("/inventory/products", response_model=list[ProductResponse])
def list_products():
    db = SessionLocal()
    try:
        products = db.query(Product).all()
        return products
    finally:
        db.close()

@app.get("/inventory/products/{product_id}", response_model=ProductResponse)
def get_product(product_id: int):
    db = SessionLocal()
    try:
        product = db.query(Product).filter(Product.id == product_id).first()
        if not product:
            raise HTTPException(status_code=404, detail="Product not found")
        return product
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

=== FILE: k8s/namespace.yaml ===
```yaml
apiVersion: v1
kind: Namespace
metadata:
  name: e-commerce
```

=== FILE: k8s/postgres-orders.yaml ===
```yaml
apiVersion: v1
kind: PersistentVolumeClaim
metadata:
  name: orders-pg-pvc
  namespace: e-commerce
spec:
  accessModes:
    - ReadWriteOnce
  resources:
    requests:
      storage: 1Gi
---
apiVersion: apps/v1
kind: Deployment
metadata:
  name: orders-postgres
  namespace: e-commerce
spec:
  replicas