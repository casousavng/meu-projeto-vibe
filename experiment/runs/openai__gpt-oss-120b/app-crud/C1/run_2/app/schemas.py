from pydantic import BaseModel, Field, validator
from typing import Optional


class ProductBase(BaseModel):
    name: str = Field(..., max_length=255)
    description: Optional[str] = None
    price_cents: int = Field(..., ge=0, description="Price in cents (integer)")

    @validator("price_cents")
    def price_must_be_positive(cls, v):
        if v < 0:
            raise ValueError("price_cents must be non‑negative")
        return v


class ProductCreate(ProductBase):
    pass


class ProductRead(ProductBase):
    id: int

    class Config:
        orm_mode = True
