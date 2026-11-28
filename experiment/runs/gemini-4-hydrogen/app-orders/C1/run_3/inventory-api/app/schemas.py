from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class ItemCreate(BaseModel):
    sku: str = Field(..., min_length=1, max_length=64)
    name: str = Field(..., min_length=1, max_length=255)
    quantity: int = Field(..., ge=0)
    unit_price_cents: int = Field(..., gt=0)


class StockAdjustment(BaseModel):
    quantity: int = Field(..., gt=0)


class ItemResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    sku: str
    name: str
    quantity: int
    unit_price_cents: int
    updated_at: datetime
