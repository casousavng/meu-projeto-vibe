"""Pydantic request/response models (strict, no extra fields)."""

from datetime import datetime
from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

SKU_PATTERN = r"^[A-Za-z0-9._-]{1,64}$"


class OrderItemIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    sku: Annotated[str, Field(pattern=SKU_PATTERN)]
    quantity: Annotated[int, Field(ge=1, le=1000)]


class OrderCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    customer_id: Annotated[str, Field(min_length=1, max_length=128)]
    items: Annotated[list[OrderItemIn], Field(min_length=1, max_length=100)]

    @field_validator("items")
    @classmethod
    def _no_duplicate_skus(cls, value: list[OrderItemIn]) -> list[OrderItemIn]:
        skus = [item.sku for item in value]
        if len(skus) != len(set(skus)):
            raise ValueError("items must not contain duplicate sku values")
        return value


class OrderItemRead(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sku: str
    quantity: int
    unit_price_cents: int


class OrderRead(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: UUID
    customer_id: str
    status: str
    total_cents: int
    created_at: datetime
    items: list[OrderItemRead]


class OrderSummary(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: UUID
    customer_id: str
    status: str
    total_cents: int
    created_at: datetime
