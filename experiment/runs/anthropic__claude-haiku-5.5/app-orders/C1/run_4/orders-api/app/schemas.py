import datetime as dt
import uuid

from pydantic import BaseModel, ConfigDict, Field, model_validator


class OrderLineIn(BaseModel):
    sku: str = Field(min_length=1, max_length=64)
    quantity: int = Field(gt=0, le=1000)


class OrderCreate(BaseModel):
    items: list[OrderLineIn] = Field(min_length=1, max_length=50)

    @model_validator(mode="after")
    def _unique_skus(self) -> "OrderCreate":
        skus = [line.sku for line in self.items]
        if len(skus) != len(set(skus)):
            raise ValueError("duplicate SKUs in order; combine quantities into one line")
        return self


class OrderItemOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    sku: str
    quantity: int
    line_status: str


class OrderOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    status: str
    failure_reason: str | None
    created_at: dt.datetime
    items: list[OrderItemOut]
