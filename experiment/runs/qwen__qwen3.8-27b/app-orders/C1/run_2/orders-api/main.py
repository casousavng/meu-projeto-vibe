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
