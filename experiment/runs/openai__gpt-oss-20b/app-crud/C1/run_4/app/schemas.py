from pydantic import BaseModel, Field, PositiveInt, Decimal
from typing import Optional


class ProductBase(BaseModel):
    name: str = Field(..., max_length=255)
    description: Optional[str] = Field(None, max_length=1024)
    price: Decimal = Field(..., gt=0)


class ProductCreate(ProductBase):
    pass


class Product(ProductBase):
    id: PositiveInt

    class Config:
        orm_mode = True
