from sqlalchemy import Column, Integer, String, DateTime, func
from .database import Base

class Order(Base):
    __tablename__ = "orders"

    id = Column(Integer, primary_key=True, index=True)
    product_id = Column(Integer, index=True)
    quantity = Column(Integer)
    status = Column(String, default="created")
    created_at = Column(DateTime(timezone=True), server_default=func.now())
