"""Request/response models for inventory-api."""

from pydantic import BaseModel, Field

SKU_PATTERN = r"^[A-Za-z0-9_-]{1,64}$"


class ReservationItem(BaseModel):
    sku: str = Field(pattern=SKU_PATTERN)
    quantity: int = Field(ge=1, le=1000)


class ReservationRequest(BaseModel):
    items: list[ReservationItem] = Field(min_length=1, max_length=50)


class InventoryItem(BaseModel):
    sku: str
    quantity: int
