from fastapi import FastAPI, HTTPException
from pydantic import BaseModel
from sqlalchemy import create_engine, Column, Integer, String, Float
from sqlalchemy.orm import declarative_base, sessionmaker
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
    stock = Column(Integer, nullable=False, default=0)
    unit_price = Column(Float, nullable=False, default=0.0)

Base.metadata.create_all(bind=engine)

# Seed some initial data if table is empty
def seed_data():
    db = SessionLocal()
    try:
        if db.query(Product).count() == 0:
            products = [
                Product(id=1, name="Laptop", stock=100, unit_price=999.99),
                Product(id=2, name="Mouse", stock=500, unit_price=29.99),
                Product(id=3, name="Keyboard", stock=300, unit_price=79.99),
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
    unit_price: float
    message: str

class ProductResponse(BaseModel):
    id: int
    name: str
    stock: int
    unit_price: float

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
        
        return ReserveResponse(
            success=True,
            unit_price=product.unit_price,
            message="Stock reserved successfully"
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
