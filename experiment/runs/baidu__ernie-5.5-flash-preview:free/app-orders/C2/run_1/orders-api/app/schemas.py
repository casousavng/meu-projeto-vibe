"""Pydantic request/response models for orders-api."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, Field, model_validator

SKU_PATTERN = r"^[A-Za-z0-9._-]{1,64}$"
EMAIL_PATTERN = r"^[^@\s]+@[^@\s]+\.[^@\s]+$"


class OrderItemIn(BaseModel):
    sku: str = Field(pattern=SKU_PATTERN)
    quantity: int = Field(gt=0, le=1000)


class OrderCreate(BaseModel):
    customer_email: str = Field(pattern=EMAIL_PATTERN, max_length=254)
    items: list[OrderItemIn] = Field(min_length=1, max_length=100)

    @model_validator(mode="after")
    def _reject_duplicate_skus(self) -> "OrderCreate":
        skus = [item.sku for item in self.items]
        if len(skus) != len(set(skus)):
            raise ValueError("items must not contain duplicate SKUs")
        return self


class OrderItemRead(BaseModel):
    sku: str
    quantity: int
    unit_price_cents: int


class OrderRead(BaseModel):
    id: UUID
    customer_email: str
    status: str
    total_cents: int
    created_at: datetime
    items: list[OrderItemRead]


class ReservationResponse(BaseModel):
    """Shape returned by inventory-api's reservation endpoint."""

    sku: str
    quantity: int
    available: int
    unit_price_cents: int
    reservation_id: int
    replayed: bool = False
