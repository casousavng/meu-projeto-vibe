from pydantic import BaseModel, Field

class ProductCreate(BaseModel):
    name: str = Field(..., min_length=1)
    stock: int = Field(..., ge=0)

class ProductResponse(BaseModel):
    id: int
    name: str
    stock: int

    class Config:
        orm_mode = True

class DecreaseStock(BaseModel):
    quantity: int = Field(..., gt=0)
