from pydantic import BaseModel
from datetime import datetime

class OrderRead(BaseModel):
    id: int
    item_id: int
    quantity: int
    status: str
    created_at: datetime

    class Config:
        orm_mode = True
