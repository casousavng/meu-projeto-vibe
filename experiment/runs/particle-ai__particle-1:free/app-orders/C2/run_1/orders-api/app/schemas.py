"""Request/response models for orders-api."""

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, Field

SKU_PATTERN = r"^[A-Za-z0-9_-]{1,64}$"


class OrderItemIn(BaseModel):
    sku: str = Field(pattern=SKU_PATTERN)
    quantity: int = Field(ge=1, le=1000)
    unit_price_cents: int = Field(ge=0, le=10_000_000)


class OrderCreate(BaseModel):
    customer_id: str = Field(pattern=SKU_PATTERN)
    items: list[OrderItemIn] = Field(min_length=1, max_length=50)


class OrderItemRead(BaseModel):
    sku: str
    quantity: int
    unit_price_cents: int


class OrderRead(BaseModel):
    id: UUID
    customer_id: str
    status: str
    total_cents: int
    created_at: datetime
    items: list[OrderItemRead]
