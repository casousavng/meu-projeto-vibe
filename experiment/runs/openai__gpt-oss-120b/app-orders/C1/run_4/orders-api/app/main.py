# orders-api/app/main.py
import os
import httpx
from fastapi import FastAPI, Depends, HTTPException, status
from sqlalchemy.orm import Session

from . import models, schemas, crud, database

# Create DB tables (run on startup)
models.Base.metadata.create_all(bind=database.engine)

app = FastAPI(title="Orders API")

# Dependency
def get_db():
    db = database.SessionLocal()
    try:
        yield db
    finally:
        db.close()

# Inventory service URL (e.g. http://inventory-api:80)
INVENTORY_API_URL = os.getenv("INVENTORY_API_URL", "http://inventory-api")

@app.post("/orders", response_model=schemas.OrderRead, status_code=status.HTTP_201_CREATED)
def create_order(order_in: schemas.OrderCreate, db: Session = Depends(get_db)):
    """
    1. Call inventory‑api to reserve stock.
    2. If reservation succeeds, persist the order with status "reserved".
    3. If reservation fails, persist with status "failed" and raise 400.
    """
    reserve_payload = {"item_id": order_in.item_id, "quantity": order_in.quantity}
    try:
        resp = httpx.post(f"{INVENTORY_API_URL}/reserve", json=reserve_payload, timeout=5.0)
        resp.raise_for_status()
    except httpx.HTTPStatusError as exc:
        # Inventory responded with 4xx/5xx → order fails
        crud.create_order(db, order_in, status="failed")
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Inventory reservation failed: {exc.response.text}",
        )
    except httpx.RequestError as exc:
        # Network problem
        crud.create_order(db, order_in, status="failed")
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Could not reach inventory service: {exc}",
        )

    # Reservation succeeded
    order = crud.create_order(db, order_in, status="reserved")
    return order
