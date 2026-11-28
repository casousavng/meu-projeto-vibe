# inventory-api/app/main.py
from fastapi import FastAPI, HTTPException, Depends, status
from sqlalchemy.orm import Session

from . import models, schemas, crud, database

# Create tables on startup (for demo purposes)
models.Base.metadata.create_all(bind=database.engine)

app = FastAPI(title="Inventory API")

def get_db():
    db = database.SessionLocal()
    try:
        yield db
    finally:
        db.close()

@app.get("/items/{item_id}", response_model=schemas.ItemRead)
def read_item(item_id: int, db: Session = Depends(get_db)):
    item = crud.get_item(db, item_id)
    if not item:
        raise HTTPException(status_code=404, detail="Item not found")
    return item

@app.post("/reserve", status_code=status.HTTP_200_OK)
def reserve_stock(payload: schemas.ReserveRequest, db: Session = Depends(get_db)):
    """
    Decrease the quantity of the requested item.
    Returns 200 on success, 400 if insufficient stock or item missing.
    """
    success = crud.reserve_stock(db, payload.item_id, payload.quantity)
    if not success:
        raise HTTPException(
            status_code=400,
            detail="Insufficient stock or item does not exist",
        )
    return {"detail": "Stock reserved"}
