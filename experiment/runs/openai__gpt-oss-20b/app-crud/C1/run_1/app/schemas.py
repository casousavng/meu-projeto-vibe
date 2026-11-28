from pydantic import BaseModel, Field, condecimal

class ProductBase(BaseModel):
    name: str = Field(..., max_length=255)
    description: str | None = Field(None, max_length=1024)
    price: condecimal(max_digits=10, decimal_places=2)

class ProductCreate(ProductBase):
    pass

class ProductRead(ProductBase):
    id: int

    class Config:
        orm_mode = True
