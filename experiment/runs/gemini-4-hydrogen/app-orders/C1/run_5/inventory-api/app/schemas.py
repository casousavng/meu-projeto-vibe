from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field


class ItemCreate(BaseModel):
    sku: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=255)
    quantity: int = Field(ge=0)
    unit_price: Decimal = Field(gt=0, max_digits=10, decimal_places=2)


class ItemResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    sku: str
    name: str
    quantity: int
    unit_price: Decimal
    updated_at: datetime


class StockAdjustmentRequest(BaseModel):
    quantity: int = Field(gt=0)


class ReserveResponse(BaseModel):
    sku: str
    reserved_quantity: int
    remaining_quantity: int
    unit_price: Decimal
