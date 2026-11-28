from datetime import datetime
from uuid import UUID
from pydantic import BaseModel, Field


SKU_PATTERN = r"^[A-Za-z0-9_-]{1,64}$"


class OrderCreateRequest(BaseModel):
    sku: str = Field(..., pattern=SKU_PATTERN)
    quantity: int = Field(..., gt=0)


class OrderResponse(BaseModel):
    id: UUID
    sku: str
    quantity: int
    total_price_cents: int
    status: str
    created_at: datetime
