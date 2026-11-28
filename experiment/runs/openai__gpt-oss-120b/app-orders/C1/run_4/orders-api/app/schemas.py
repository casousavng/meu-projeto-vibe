# orders-api/app/schemas.py
from pydantic import BaseModel, PositiveInt

class OrderCreate(BaseModel):
    item_id: PositiveInt
    quantity: PositiveInt

class OrderRead(BaseModel):
    id: int
    item_id: int
    quantity: int
    status: str

    class Config:
        orm_mode = True
