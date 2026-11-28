# orders-api/app/models.py
from sqlalchemy import Column, Integer, String, ForeignKey
from .database import Base

class Order(Base):
    __tablename__ = "orders"

    id = Column(Integer, primary_key=True, index=True)
    item_id = Column(Integer, nullable=False)
    quantity = Column(Integer, nullable=False)
    status = Column(String, default="created")  # e.g. created, reserved, failed
