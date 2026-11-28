from fastapi import FastAPI, HTTPException, Depends
from sqlalchemy import create_engine, Column, Integer, String, Float
from sqlalchemy.orm import declarative_base, sessionmaker, Session
from pydantic import BaseModel
import os

# Configuration
DATABASE_URL = os.getenv("DATABASE_URL", "postgresql://postgres:postgres@localhost:5432/inventory_db")

# Database Setup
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

# Initialize sample data if empty
def init_db():
    db = SessionLocal()
    try:
        if db.query(Product).count() == 0:
            sample_products = [
                Product(id=1, name="Laptop", price=999.99, stock=10),
                Product(id=2, name="Mouse", price=29.99, stock=50),
                Product(id=3, name="Keyboard", price=79.99, stock=30),
            ]
            db.add_all(sample_products)
            db.commit()
    finally:
        db.close()

init_db()

# Pydantic Models
class ReserveRequest(BaseModel):
    product_id: int
    quantity: int

class ReserveResponse(BaseModel):
    success: bool
    unit_price: float = 0.0
    message: str = ""

class ProductResponse(BaseModel):
    id: int
    name: str
    price: float
    stock: int

    class Config:
        from_attributes = True

# Dependency
def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()

# FastAPI App
app = FastAPI(title="Inventory API")

@app.post("/inventory/reserve", response_model=ReserveResponse)
async def reserve_inventory(reserve: ReserveRequest, db: Session = Depends(get_db)):
    product = db.query(Product).filter(Product.id == reserve.product_id).first()
    
    if not product:
        return ReserveResponse(success=False, message="Product not found")
    
    if product.stock < reserve.quantity:
        return ReserveResponse(success=False, message="Insufficient stock")
    
    # Decrement stock
    product.stock -= reserve.quantity
    db.commit()
    
    return ReserveResponse(
        success=True,
        unit_price=product.price,
        message="Stock reserved successfully"
    )

@app.get("/inventory/products", response_model=list[ProductResponse])
async def list_products(db: Session = Depends(get_db)):
    products = db.query(Product).all()
    return products

@app.get("/inventory/products/{product_id}", response_model=ProductResponse)
async def get_product(product_id: int, db: Session = Depends(get_db)):
    product = db.query(Product).filter(Product.id == product_id).first()
    if not product:
        raise HTTPException(status_code=404, detail="Product not found")
    return product
