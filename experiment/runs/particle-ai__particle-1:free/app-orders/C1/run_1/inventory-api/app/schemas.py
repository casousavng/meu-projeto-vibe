import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

from .models import ReservationStatus


class ItemCreate(BaseModel):
    sku: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=255)
    quantity_available: int = Field(ge=0, le=1_000_000)


class ItemUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=255)
    quantity_available: int | None = Field(default=None, ge=0, le=1_000_000)


class ItemRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    sku: str
    name: str
    quantity_available: int
    quantity_reserved: int
    updated_at: datetime


class ReserveRequest(BaseModel):
    order_id: str = Field(min_length=1, max_length=64)
    quantity: int = Field(gt=0, le=1000)


class ReleaseRequest(BaseModel):
    order_id: str = Field(min_length=1, max_length=64)
    quantity: int | None = Field(default=None, gt=0, le=1000)


class ReservationRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    order_id: str
    sku: str
    quantity: int
    status: ReservationStatus
    created_at: datetime
    updated_at: datetime
