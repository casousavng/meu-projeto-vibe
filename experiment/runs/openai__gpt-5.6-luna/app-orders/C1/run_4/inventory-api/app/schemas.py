from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field


class InventoryItemCreate(BaseModel):
    sku: str = Field(min_length=1, max_length=100)
    name: str = Field(min_length=1, max_length=255)
    available_quantity: int = Field(ge=0)
    unit_price: Decimal = Field(gt=0, decimal_places=2)


class InventoryItemResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    sku: str
    name: str
    available_quantity: int
    unit_price: Decimal
    updated_at: datetime


class ReservationRequest(BaseModel):
    sku: str = Field(min_length=1, max_length=100)
    quantity: int = Field(gt=0, le=10000)
