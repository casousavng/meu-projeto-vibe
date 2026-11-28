# inventory-api/app/schemas.py
from pydantic import BaseModel, PositiveInt, conint


class ProductCreate(BaseModel):
    name: str
    quantity: conint(ge=0)


class ProductResponse(BaseModel):
    id: int
    name: str
    quantity: int

    class Config:
        orm_mode = True


class ReservationRequest(BaseModel):
    product_id: PositiveInt
    quantity: PositiveInt
