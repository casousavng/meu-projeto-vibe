"""Pydantic request/response models for inventory-api."""

from __future__ import annotations

from uuid import UUID

from pydantic import BaseModel, Field

SKU_PATTERN = r"^[A-Za-z0-9._-]{1,64}$"


class ReservationRequest(BaseModel):
    sku: str = Field(pattern=SKU_PATTERN)
    quantity: int = Field(gt=0, le=1000)
    idempotency_key: UUID


class ReleaseRequest(BaseModel):
    sku: str = Field(pattern=SKU_PATTERN)
    idempotency_key: UUID


class ReservationResponse(BaseModel):
    sku: str
    quantity: int
    available: int
    unit_price_cents: int
    reservation_id: int
    replayed: bool = False


class ReleaseResponse(BaseModel):
    released: bool


class ItemRead(BaseModel):
    sku: str
    name: str
    unit_price_cents: int
    stock: int
    reserved: int
    available: int
