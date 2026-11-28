from pydantic import BaseModel, Field
from typing import Optional
from datetime import datetime

class ProductCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    description: Optional[str] = None
    price: float = Field(..., gt=0)
    stock_quantity: int = Field(..., ge=0)

class ProductUpdate(BaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=100)
    description: Optional[str] = None
    price: Optional[float] = Field(None, gt=0)
    stock_quantity: Optional[int] = Field(None, ge=0)

class ProductRead(ProductCreate):
    id: int
    created_at: datetime
    updated_at: Optional[datetime] = None

    class Config:
        from_attributes = True

class InventoryCheckRequest(BaseModel):
    product_id: int
    quantity: int

class InventoryCheckResponse(BaseModel):
    product_id: int
    quantity: int
    available: bool
    price_per_unit: Optional[float] = None

class InventoryAdjustRequest(BaseModel):
    product_id: int
    quantity: int
