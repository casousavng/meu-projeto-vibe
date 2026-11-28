# inventory-api/app/schemas.py
from pydantic import BaseModel, PositiveInt

class ItemRead(BaseModel):
    id: int
    name: str
    quantity: int

    class Config:
        orm_mode = True

class ReserveRequest(BaseModel):
    item_id: PositiveInt
    quantity: PositiveInt
