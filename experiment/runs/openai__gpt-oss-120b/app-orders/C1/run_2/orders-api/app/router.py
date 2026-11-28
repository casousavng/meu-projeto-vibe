import os
from fastapi import APIRouter, HTTPException, Depends
from sqlalchemy.orm import Session
import httpx

from . import schemas, models, database

router = APIRouter(prefix="/orders", tags=["orders"])

# Dependency to get DB session
def get_db():
    db = database.SessionLocal()
    try:
        yield db
    finally:
        db.close()

INVENTORY_API_URL = os.getenv("INVENTORY_API_URL", "http://inventory-service:8000")

@router.post("/", response_model=schemas.OrderResponse)
def create_order(order: schemas.OrderCreate, db: Session = Depends(get_db)):
    # 1. Verify product exists & stock via inventory‑api
    with httpx.Client() as client:
        product_resp = client.get(f"{INVENTORY_API_URL}/products/{order.product_id}")
        if product_resp.status_code != 200:
            raise HTTPException(status_code=404, detail="Product not found in inventory")
        product = product_resp.json()
        if product["stock"] < order.quantity:
            raise HTTPException(status_code=400, detail="Insufficient stock")

        # 2. Decrease stock
        dec_resp = client.post(
            f"{INVENTORY_API_URL}/products/{order.product_id}/decrease",
            json={"quantity": order.quantity},
        )
        if dec_resp.status_code != 200:
            raise HTTPException(status_code=500, detail="Failed to update inventory")

    # 3. Persist order
    db_order = models.Order(product_id=order.product_id, quantity=order.quantity)
    db.add(db_order)
    db.commit()
    db.refresh(db_order)
    return db_order
