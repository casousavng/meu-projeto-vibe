from datetime import datetime

from pydantic import BaseModel, EmailStr, Field


class OrderItem(BaseModel):
    sku: str = Field(min_length=1, max_length=100)
    quantity: int = Field(gt=0, le=1000)


class OrderCreate(BaseModel):
    customer_email: EmailStr
    items: list[OrderItem] = Field(min_length=1)


class OrderResponse(BaseModel):
    id: int
    customer_email: EmailStr
    status: str
    items: list[OrderItem]
    created_at: datetime

    model_config = {"from_attributes": True}
