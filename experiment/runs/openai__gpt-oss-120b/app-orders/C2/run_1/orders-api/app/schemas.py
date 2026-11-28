from pydantic import BaseModel, Field
from datetime import datetime

class OrderCreate(BaseModel):
    product_id: int = Field(..., gt=0)
    quantity: int = Field(..., gt=0)

class OrderResponse(BaseModel):
    id: int
    product_id: int
    quantity: int
    created_at: datetime
