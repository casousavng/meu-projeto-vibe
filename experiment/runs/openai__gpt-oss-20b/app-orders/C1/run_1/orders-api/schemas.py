from pydantic import BaseModel, Field

class OrderCreate(BaseModel):
    product_id: int = Field(..., gt=0)
    quantity: int = Field(..., gt=0)

class OrderOut(BaseModel):
    id: int
    product_id: int
    quantity: int
    status: str
    created_at: str

    class Config:
        orm_mode = True
