from pydantic import BaseModel, Field, PositiveInt, condecimal
from typing import Optional


class ProductBase(BaseModel):
    name: str = Field(..., max_length=255)
    description: Optional[str] = Field(None, max_length=1024)
    price: condecimal(gt=0, max_digits=10, decimal_places=2)


class ProductCreate(ProductBase):
    pass


class ProductRead(ProductBase):
    id: PositiveInt

    class Config:
        orm_mode = True
