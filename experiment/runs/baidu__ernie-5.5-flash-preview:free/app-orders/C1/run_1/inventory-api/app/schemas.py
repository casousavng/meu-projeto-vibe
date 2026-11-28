"""Pydantic request/response models for inventory-api."""

from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field


class ProductCreate(BaseModel):
    sku: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=255)
    stock: int = Field(default=0, ge=0)
    price: Decimal = Field(default=Decimal("0"), ge=0)


class ProductOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    sku: str
    name: str
    stock: int
    price: Decimal


class QuantityRequest(BaseModel):
    quantity: int = Field(gt=0, le=1_000_000)


class AvailabilityOut(BaseModel):
    sku: str
    requested: int
    stock: int
    available: bool
