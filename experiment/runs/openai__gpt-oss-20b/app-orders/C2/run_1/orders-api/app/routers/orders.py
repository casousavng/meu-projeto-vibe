from fastapi import APIRouter, HTTPException, Depends
from pydantic import BaseModel, Field
import httpx
import uuid
from app.database import get_pool

router = APIRouter(prefix="/orders", tags=["orders"])

class OrderCreate(BaseModel):
    item_id: int = Field(..., gt=0)
    quantity: int = Field(..., gt=0)

class Order(BaseModel):
    id: str
    item_id: int
    quantity: int

@router.post("/", response_model=Order)
async def create_order(order: OrderCreate, inventory_url: str = Depends(lambda: os.getenv("INVENTORY_URL"))):
    # Check inventory
    async with httpx.AsyncClient() as client:
        resp = await client.get(f"{inventory_url}/inventory/{order.item_id}")
        if resp.status_code != 200:
            raise HTTPException(status_code=404, detail="Item not found")
        data = resp.json()
        if data["stock"] < order.quantity:
            raise HTTPException(status_code=400, detail="Insufficient stock")

    # Persist order
    pool = await get_pool()
    order_id = str(uuid.uuid4())
    await pool.execute(
        """
        INSERT INTO orders (id, item_id, quantity)
        VALUES ($1, $2, $3)
        """,
        order_id,
        order.item_id,
        order.quantity,
    )
    return Order(id=order_id, item_id=order.item_id, quantity=order.quantity)

@router.get("/{order_id}", response_model=Order)
async def get_order(order_id: str):
    pool = await get_pool()
    row = await pool.fetchrow(
        """
        SELECT id, item_id, quantity FROM orders WHERE id = $1
        """,
        order_id,
    )
    if not row:
        raise HTTPException(status_code=404, detail="Order not found")
    return Order(**row)
