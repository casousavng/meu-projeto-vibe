from fastapi import FastAPI, Depends, HTTPException, status
from sqlalchemy.orm import Session
import httpx
import os

from .database import SessionLocal, engine
from . import models, schemas

models.Base.metadata.create_all(bind=engine)

app = FastAPI(title="Orders API")

# Dependency
def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()

INVENTORY_API_URL = os.getenv("INVENTORY_API_URL", "http://inventory-api:8000")

@app.post("/orders", response_model=schemas.OrderOut, status_code=status.HTTP_201_CREATED)
def create_order(order: schemas.OrderCreate, db: Session = Depends(get_db)):
    # Check inventory
    async with httpx.AsyncClient() as client:
        resp = await client.get(f"{INVENTORY_API_URL}/inventory/{order.product_id}")
        if resp.status_code != 200:
            raise HTTPException(status_code=502, detail="Inventory service unavailable")
        inventory = resp.json()
        if inventory["quantity"] < order.quantity:
            raise HTTPException(status_code=400, detail="Insufficient inventory")

        # Reserve inventory
        reserve_resp = await client.post(
            f"{INVENTORY_API_URL}/inventory/reserve",
            json={"product_id": order.product_id, "quantity": order.quantity},
        )
        if reserve_resp.status_code != 200:
            raise HTTPException(status_code=502, detail="Failed to reserve inventory")

    # Persist order
    db_order = models.Order(
        product_id=order.product_id,
        quantity=order.quantity,
        status="created",
    )
    db.add(db_order)
    db.commit()
    db.refresh(db_order)
    return db_order
