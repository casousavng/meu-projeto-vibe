from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class ItemUpsert(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    unit_price_cents: int = Field(ge=0)
    quantity_available: int = Field(ge=0)


class ItemOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    sku: str
    name: str
    unit_price_cents: int
    quantity_available: int
    updated_at: datetime


class ReservationLineIn(BaseModel):
    sku: str = Field(min_length=1, max_length=64)
    quantity: int = Field(gt=0, le=1000)


class ReservationIn(BaseModel):
    order_id: str = Field(min_length=1, max_length=64)
    items: list[ReservationLineIn] = Field(min_length=1, max_length=100)


class ReservationLineOut(BaseModel):
    sku: str
    quantity: int
    unit_price_cents: int


class ReservationOut(BaseModel):
    order_id: str
    status: str
    lines: list[ReservationLineOut]
