from pydantic import BaseModel, Field

class OrderCreate(BaseModel):
    item_id: int = Field(..., gt=0)
    quantity: int = Field(..., gt=0)

class OrderResponse(BaseModel):
    id: int
    item_id: int
    quantity: int
    created_at: str
