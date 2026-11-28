# inventory-api/app/crud.py
from sqlalchemy.orm import Session
from . import models, schemas

def get_item(db: Session, item_id: int):
    return db.query(models.Item).filter(models.Item.id == item_id).first()

def reserve_stock(db: Session, item_id: int, qty: int) -> bool:
    """Return True if reservation succeeded, False otherwise."""
    item = get_item(db, item_id)
    if item is None or item.quantity < qty:
        return False
    item.quantity -= qty
    db.commit()
    return True
