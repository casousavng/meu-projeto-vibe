from pydantic import BaseModel, Field
from typing import Optional
from datetime import datetime
from .models import OrderStatus

class OrderCreate(BaseModel):
    customer_name: str = Field(..., min_length=1, max_length=100)
    product_id: int = Field(..., gt=0)
    quantity: int = Field(..., gt=0)

class OrderRead(OrderCreate):
    id: int
    total_price: float
    status: OrderStatus
    created_at: datetime
    updated_at: Optional[datetime] = None

    class Config:
        from_attributes = True

class InventoryCheck(BaseModel):
    product_id: int
    quantity: int
    available: bool
    price_per_unit: Optional[float] = None
