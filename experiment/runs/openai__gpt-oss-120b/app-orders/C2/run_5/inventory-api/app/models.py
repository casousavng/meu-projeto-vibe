from pydantic import BaseModel, Field


class StockReserve(BaseModel):
    product_id: int = Field(..., gt=0)
    quantity: int = Field(..., gt=0)


class StockRead(BaseModel):
    product_id: int
    quantity: int
