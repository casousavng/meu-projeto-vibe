from pydantic import BaseModel, Field


class ItemResponse(BaseModel):
    sku: str
    name: str
    stock: int
    unit_price_cents: int


class ReserveRequest(BaseModel):
    quantity: int = Field(..., gt=0, le=10000)


class ReserveResponse(BaseModel):
    sku: str
    reserved_quantity: int
    remaining_stock: int
    unit_price_cents: int


class ReleaseRequest(BaseModel):
    quantity: int = Field(..., gt=0, le=10000)


class ReleaseResponse(BaseModel):
    sku: str
    released_quantity: int
    current_stock: int
