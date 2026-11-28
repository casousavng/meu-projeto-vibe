from pydantic import BaseModel, Field

class InventoryResponse(BaseModel):
    product_id: int = Field(..., gt=0)
    available_quantity: int = Field(..., ge=0)
