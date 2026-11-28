from pydantic import BaseModel, Field
from decimal import Decimal
from typing import Optional


class ProductBase(BaseModel):
    name: str = Field(..., max_length=100, example="Widget")
    description: Optional[str] = Field(None, max_length=500, example="A useful widget")
    price: Decimal = Field(..., gt=0, example=19.99)


class ProductCreate(ProductBase):
    pass


class ProductRead(ProductBase):
    id: int

    class Config:
        orm_mode = True
