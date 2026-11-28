=== FILE: requirements.txt ===
```text
fastapi==0.104.1
uvicorn[standard]==0.24.0
sqlalchemy==2.0.23
psycopg2-binary==2.9.9
pydantic==2.5.2
httpx==0.25.2
python-dotenv==1.0.0
```

=== FILE: orders-api/main.py ===
```python
from fastapi import FastAPI, HTTPException
from sqlalchemy import create_engine, Column, Integer, String, Float, DateTime, ForeignKey
from sqlalchemy.orm import declarative_base, sessionmaker
from pydantic import BaseModel
import httpx
import os
from datetime import datetime

# Configuration
DATABASE_URL = os.getenv("DATABASE_URL", "postgresql://postgres:postgres@localhost:5432/orders_db")
INVENTORY_API_URL = os.getenv("INVENTORY_API_URL", "http://inventory-api:8000")

# Database setup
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

# Create tables
Base.metadata.create_all(bind=engine)

app = FastAPI(title="Orders API")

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

@app.get("/health")
def health_check():
    return {"status": "healthy"}

@app.post("/orders", response_model=OrderResponse)
def create_order(order: OrderCreate):
    # Check inventory via inventory-api
    try:
        with httpx.Client() as client:
            response = client.get(f"{INVENTORY_API_URL}/inventory/{order.product_id}")
            if response.status_code != 200:
                raise HTTPException(status_code=404, detail="Product not found in inventory")
            
            inventory_data = response.json()
            if inventory_data["quantity"] < order.quantity:
                raise HTTPException(status_code=400, detail="Insufficient inventory")
            
            # Reserve inventory
            reserve_response = client.post(
                f"{INVENTORY_API_URL}/inventory/{order.product_id}/reserve",
                json={"quantity": order.quantity}
            )
            if reserve_response.status_code != 200:
                raise HTTPException(status_code=500, detail="Failed to reserve inventory")
            
            price = inventory_data["price"]
            total_price = price * order.quantity
            
    except httpx.RequestError:
        raise HTTPException(status_code=503, detail="Inventory service unavailable")
    except HTTPException as e:
        raise e
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error processing order: {str(e)}")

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
        raise HTTPException(status_code=500, detail=f"Database error: {str(e)}")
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
from sqlalchemy import create_engine, Column, Integer, String, Float
from sqlalchemy.orm import declarative_base, sessionmaker
from pydantic import BaseModel
import os

# Configuration
DATABASE_URL = os.getenv("DATABASE_URL", "postgresql://postgres:postgres@localhost:5432/inventory_db")

# Database setup
engine = create_engine(DATABASE_URL)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()

class Product(Base):
    __tablename__ = "products"
    
    id = Column(Integer, primary_key=True, index=True)
    name = Column(String, nullable=False)
    price = Column(Float, nullable=False)
    quantity = Column(Integer, nullable=False, default=0)

# Create tables
Base.metadata.create_all(bind=engine)

# Seed initial data if empty
def seed_data():
    db = SessionLocal()
    try:
        if db.query(Product).count() == 0:
            products = [
                Product(id=1, name="Laptop", price=999.99, quantity=100),
                Product(id=2, name="Mouse", price=29.99, quantity=500),
                Product(id=3, name="Keyboard", price=79.99, quantity=300),
            ]
            db.add_all(products)
            db.commit()
    finally:
        db.close()

seed_data()

app = FastAPI(title="Inventory API")

# Pydantic models
class ProductResponse(BaseModel):
    id: int
    name: str
    price: float
    quantity: int

    class Config:
        from_attributes = True

class ReserveRequest(BaseModel):
    quantity: int

@app.get("/health")
def health_check():
    return {"status": "healthy"}

@app.get("/inventory/{product_id}", response_model=ProductResponse)
def get_product(product_id: int):
    db = SessionLocal()
    try:
        product = db.query(Product).filter(Product.id == product_id).first()
        if not product:
            raise HTTPException(status_code=404, detail="Product not found")
        return product
    finally:
        db.close()

@app.post("/inventory/{product_id}/reserve")
def reserve_inventory(product_id: int, reserve: ReserveRequest):
    db = SessionLocal()
    try:
        product = db.query(Product).filter(Product.id == product_id).first()
        if not product:
            raise HTTPException(status_code=404, detail="Product not found")
        
        if product.quantity < reserve.quantity:
            raise HTTPException(status_code=400, detail="Insufficient inventory")
        
        product.quantity -= reserve.quantity
        db.commit()
        db.refresh(product)
        return {"message": "Inventory reserved successfully", "remaining_quantity": product.quantity}
    except HTTPException:
        db.rollback()
        raise
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=500, detail=f"Error reserving inventory: {str(e)}")
    finally:
        db.close()

@app.get("/inventory", response_model=list[ProductResponse])
def list_products():
    db = SessionLocal()
    try:
        products = db.query(Product).all()
        return products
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
  name: microservices
```

=== FILE