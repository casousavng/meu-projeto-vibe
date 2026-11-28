from pydantic import BaseModel, ConfigDict, Field


class ProductUpsert(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    quantity: int = Field(ge=0)


class ProductOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    sku: str
    name: str
    quantity: int


class ReservationLine(BaseModel):
    sku: str = Field(min_length=1, max_length=64)
    quantity: int = Field(gt=0)


class ReservationRequest(BaseModel):
    reservation_id: str = Field(min_length=1, max_length=64)
    items: list[ReservationLine] = Field(min_length=1)


class ReservationOut(BaseModel):
    reservation_id: str
    status: str
    items: list[ReservationLine]
