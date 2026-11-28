# orders-api/app/schemas.py
from datetime import datetime
from typing import List
from pydantic import BaseModel, PositiveInt


class OrderItemCreate(BaseModel):
    product_id: PositiveInt
    quantity: PositiveInt


class OrderCreate(BaseModel):
    items: List[OrderItemCreate]


class OrderItemResponse(BaseModel):
    product_id: int
    quantity: int

    class Config:
        orm_mode = True


class OrderResponse(BaseModel):
    id: int
    created_at: datetime
    items: List[OrderItemResponse]

    class Config:
        orm_mode = True
