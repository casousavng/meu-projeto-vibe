from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field


class ItemCreate(BaseModel):
    sku: str = Field(..., min_length=1, max_length=64)
    name: str = Field(..., min_length=1, max_length=255)
    unit_price: Decimal = Field(..., ge=0, decimal_places=2)
    stock: int = Field(..., ge=0)


class ItemResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    sku: str
    name: str
    unit_price: Decimal
    stock: int
    created_at: datetime
    updated_at: datetime


class StockAdjustmentRequest(BaseModel):
    quantity: int = Field(..., gt=0)


class StockReservationResponse(BaseModel):
    sku: str
    reserved_quantity: int
    remaining_stock: int
    unit_price: Decimal
