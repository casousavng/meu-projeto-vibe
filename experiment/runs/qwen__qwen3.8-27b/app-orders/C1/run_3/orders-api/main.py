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
