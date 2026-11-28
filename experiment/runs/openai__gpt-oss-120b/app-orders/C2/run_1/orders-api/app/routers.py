from fastapi import APIRouter, HTTPException, Depends
from . import schemas, database
import httpx
import os

router = APIRouter(prefix="/orders", tags=["orders"])

INVENTORY_SERVICE_URL = os.getenv("INVENTORY_SERVICE_URL", "http://inventory-api:8000")

@router.post("/", response_model=schemas.OrderResponse)
async def create_order(order: schemas.OrderCreate):
    # Verify inventory via inventory-api
    async with httpx.AsyncClient() as client:
        resp = await client.get(f"{INVENTORY_SERVICE_URL}/inventory/{order.product_id}")
        if resp.status_code != 200:
            raise HTTPException(status_code=502, detail="Inventory service unavailable")
        inventory = resp.json()
        if inventory["available_quantity"] < order.quantity:
            raise HTTPException(status_code=400, detail="Insufficient stock")

    # Insert order into DB
    async with database.get_connection() as conn:
        insert_sql = """
            INSERT INTO orders (product_id, quantity)
            VALUES ($1, $2)
            RETURNING id, product_id, quantity, created_at;
        """
        row = await conn.fetchrow(insert_sql, order.product_id, order.quantity)
        if not row:
            raise HTTPException(status_code=500, detail="Failed to create order")
        return schemas.OrderResponse(
            id=row["id"],
            product_id=row["product_id"],
            quantity=row["quantity"],
            created_at=row["created_at"]
        )
