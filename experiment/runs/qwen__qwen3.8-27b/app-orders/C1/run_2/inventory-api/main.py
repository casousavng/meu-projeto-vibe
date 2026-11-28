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
