from pydantic import BaseModel

class OrderCreate(BaseModel):
    product_id: int
    quantity: int

class OrderRead(OrderCreate):
    id: int
    status: str

    class Config:
        orm_mode = True
