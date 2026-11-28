from datetime import datetime
from uuid import UUID
from pydantic import BaseModel, Field


class CreateOrderRequest(BaseModel):
    sku: str = Field(..., min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")
    quantity: int = Field(..., gt=0, le=10000)


class OrderResponse(BaseModel):
    id: UUID
    sku: str
    quantity: int
    unit_price_cents: int
    total_cents: int
    status: str
    created_at: datetime
