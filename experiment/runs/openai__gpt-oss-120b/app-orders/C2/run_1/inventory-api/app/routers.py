from fastapi import APIRouter, HTTPException, Depends
from . import schemas, database

router = APIRouter(prefix="/inventory", tags=["inventory"])

@router.get("/{product_id}", response_model=schemas.InventoryResponse)
async def get_inventory(product_id: int):
    async with database.get_connection() as conn:
        query = "SELECT product_id, available_quantity FROM inventory WHERE product_id = $1;"
        row = await conn.fetchrow(query, product_id)
        if not row:
            raise HTTPException(status_code=404, detail="Product not found")
        return schemas.InventoryResponse(
            product_id=row["product_id"],
            available_quantity=row["available_quantity"]
        )
