import uuid

from pydantic import BaseModel, ConfigDict, Field


class StockItemUpsert(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    quantity_available: int = Field(ge=0)


class StockItemOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    sku: str
    name: str
    quantity_available: int


class LineItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    sku: str = Field(min_length=1, max_length=64)
    quantity: int = Field(gt=0, le=10_000)


class ReservationIn(BaseModel):
    reservation_id: uuid.UUID
    items: list[LineItem] = Field(min_length=1, max_length=100)


class ReservationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    reservation_id: uuid.UUID
    status: str
    lines: list[LineItem]
