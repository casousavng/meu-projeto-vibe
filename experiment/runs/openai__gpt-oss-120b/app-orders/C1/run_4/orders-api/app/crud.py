# orders-api/app/crud.py
from sqlalchemy.orm import Session
from . import models, schemas

def create_order(db: Session, order_in: schemas.OrderCreate, status: str) -> models.Order:
    db_order = models.Order(
        item_id=order_in.item_id,
        quantity=order_in.quantity,
        status=status,
    )
    db.add(db_order)
    db.commit()
    db.refresh(db_order)
    return db_order
