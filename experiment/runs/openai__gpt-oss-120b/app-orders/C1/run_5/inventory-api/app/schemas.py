from pydantic import BaseModel, PositiveInt, conint

class ItemCreate(BaseModel):
    name: str
    quantity: conint(ge=0) = 0

class ItemRead(BaseModel):
    id: int
    name: str
    quantity: int

    class Config:
        orm_mode = True

class StockAdjustment(BaseModel):
    delta: int  # can be positive (restock) or negative (reserve)
