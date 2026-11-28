from pydantic import BaseModel, Field
from typing import List

class OrderItemCreate(BaseModel):
    item_id: int = Field(..., gt=0)
    quantity: int = Field(..., gt=0)

class OrderCreate(BaseModel):
    customer_name: str
    items: List[OrderItemCreate]

class OrderItemOut(BaseModel):
    id: int
    item_id: int
    quantity: int

    class Config:
        orm_mode = True

class OrderOut(BaseModel):
    id: int
    customer_name: str
    created_at: str
    items: List[OrderItemOut]

    class Config:
        orm_mode = True
