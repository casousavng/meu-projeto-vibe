from pydantic import BaseModel, Field


class InventoryItem(BaseModel):
    sku: str = Field(min_length=1, max_length=100)
    quantity: int = Field(gt=0, le=1000)


class ReservationRequest(BaseModel):
    items: list[InventoryItem] = Field(min_length=1)


class ProductCreate(BaseModel):
    sku: str = Field(min_length=1, max_length=100)
    name: str = Field(min_length=1, max_length=255)
    quantity: int = Field(ge=0)


class ProductResponse(ProductCreate):
    id: int

    model_config = {"from_attributes": True}
