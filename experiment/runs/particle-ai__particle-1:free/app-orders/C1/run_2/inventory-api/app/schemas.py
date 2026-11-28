from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class InventoryItemIn(BaseModel):
    name: str = Field(default="", max_length=255)
    quantity_available: int = Field(ge=0)
    unit_price_cents: int = Field(ge=0)


class InventoryItemOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    sku: str
    name: str
    quantity_available: int
    quantity_reserved: int
    unit_price_cents: int


class ReservationItemIn(BaseModel):
    sku: str = Field(min_length=1, max_length=64)
    quantity: int = Field(gt=0, le=1000)


class ReservationIn(BaseModel):
    order_id: UUID
    items: list[ReservationItemIn] = Field(min_length=1)


class ReservationLineOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    sku: str
    quantity: int


class ReservationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    order_id: UUID
    status: str
    created_at: datetime
    lines: list[ReservationLineOut]
