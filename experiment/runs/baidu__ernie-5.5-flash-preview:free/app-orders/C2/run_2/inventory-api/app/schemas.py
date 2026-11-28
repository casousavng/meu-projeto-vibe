"""Pydantic request/response models (strict, no extra fields)."""

from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

SKU_PATTERN = r"^[A-Za-z0-9._-]{1,64}$"


class ReservationItemIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    sku: Annotated[str, Field(pattern=SKU_PATTERN)]
    quantity: Annotated[int, Field(ge=1, le=1000)]


class ReservationCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    items: Annotated[list[ReservationItemIn], Field(min_length=1, max_length=100)]

    @field_validator("items")
    @classmethod
    def _no_duplicate_skus(
        cls, value: list[ReservationItemIn]
    ) -> list[ReservationItemIn]:
        skus = [item.sku for item in value]
        if len(skus) != len(set(skus)):
            raise ValueError("items must not contain duplicate sku values")
        return value


class ReservationItemRead(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sku: str
    quantity: int
    unit_price_cents: int


class ReservationRead(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reservation_id: UUID
    total_cents: int
    items: list[ReservationItemRead]


class ItemRead(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sku: str
    name: str
    unit_price_cents: int
    stock: int
    reserved: int
