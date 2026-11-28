from pydantic import BaseModel, ConfigDict, Field


class ItemCreate(BaseModel):
    sku: str = Field(..., min_length=1, max_length=64)
    name: str = Field(..., min_length=1, max_length=255)
    stock: int = Field(..., ge=0)


class ItemRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    sku: str
    name: str
    stock: int


class StockAdjustment(BaseModel):
    quantity: int = Field(..., gt=0)


class ReserveResponse(BaseModel):
    sku: str
    reserved_quantity: int
    remaining_stock: int
