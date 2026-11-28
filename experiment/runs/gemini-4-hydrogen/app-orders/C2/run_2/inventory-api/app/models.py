from datetime import datetime
from pydantic import BaseModel, Field


SKU_PATTERN = r"^[A-Za-z0-9_-]{1,64}$"


class ItemUpsertRequest(BaseModel):
    sku: str = Field(..., pattern=SKU_PATTERN)
    name: str = Field(..., min_length=1, max_length=255)
    quantity: int = Field(..., ge=0)
    unit_price_cents: int = Field(..., ge=0)


class StockAdjustmentRequest(BaseModel):
    quantity: int = Field(..., gt=0)


class ItemResponse(BaseModel):
    sku: str
    name: str
    quantity: int
    unit_price_cents: int
    updated_at: datetime
