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
