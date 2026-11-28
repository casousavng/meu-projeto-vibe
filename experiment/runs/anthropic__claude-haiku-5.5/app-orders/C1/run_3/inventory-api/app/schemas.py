from pydantic import BaseModel, ConfigDict, Field


class ItemIn(BaseModel):
    sku: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=200)
    quantity_available: int = Field(ge=0)


class ItemOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    sku: str
    name: str
    quantity_available: int


class ReservationLine(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    sku: str = Field(min_length=1, max_length=64)
    quantity: int = Field(gt=0)


class ReserveIn(BaseModel):
    order_id: str = Field(min_length=1, max_length=64)
    items: list[ReservationLine] = Field(min_length=1, max_length=100)


class ReservationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    order_id: str
    status: str
    lines: list[ReservationLine]
