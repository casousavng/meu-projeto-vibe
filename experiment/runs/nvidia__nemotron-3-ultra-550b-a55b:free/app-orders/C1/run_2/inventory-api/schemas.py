from pydantic import BaseModel, ConfigDict
from typing import Optional
from decimal import Decimal

class ProductBase(BaseModel):
    sku: str
    name: str
    quantity: int
    price: Decimal

class ProductCreate(ProductBase):
    pass

class ProductUpdate(BaseModel):
    name: Optional[str] = None
    quantity: Optional[int] = None
    price: Optional[Decimal] = None

class ProductResponse(ProductBase):
    id: int
    model_config = ConfigDict(from_attributes=True)
