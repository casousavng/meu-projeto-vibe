=== FILE: orders-api/app/main.py ===
```python
from fastapi import FastAPI
from app.routers import orders, inventory

app = FastAPI(title="Orders API")

app.include_router(orders.router)
app.include_router(inventory.router)

@app.get("/health")
async def health():
    return {"status": "ok"}
```

=== FILE: orders-api/app/database.py ===
```python
import os
import asyncpg
from typing import Optional

DB_HOST = os.getenv("DB_HOST", "postgres")
DB_PORT = int(os.getenv("DB_PORT", "5432"))
DB_USER = os.getenv("DB_USER")
DB_PASSWORD = os.getenv("DB_PASSWORD")
DB_NAME = os.getenv("DB_NAME", "ordersdb")

_pool: Optional[asyncpg.pool.Pool] = None

async def init_db():
    global _pool
    _pool = await asyncpg.create_pool(
        host=DB_HOST,
        port=DB_PORT,
        user=DB_USER,
        password=DB_PASSWORD,
        database=DB_NAME,
        min_size=1,
        max_size=10,
    )

async def get_pool() -> asyncpg.pool.Pool:
    if _pool is None:
        await init_db()
    return _pool
```

=== FILE: orders-api/app/routers/orders.py ===
```python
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
```

=== FILE: orders-api/app/routers/inventory.py ===
```python
from fastapi import APIRouter, HTTPException
import os
from app.database import get_pool

router = APIRouter(prefix="/inventory", tags=["inventory"])

@router.get("/{item_id}")
async def get_inventory(item_id: int):
    pool = await get_pool()
    row = await pool.fetchrow(
        """
        SELECT item_id, stock FROM inventory WHERE item_id = $1
        """,
        item_id,
    )
    if not row:
        raise HTTPException(status_code=404, detail="Item not found")
    return {"item_id": row["item_id"], "stock": row["stock"]}

@router.post("/{item_id}/decrement")
async def decrement_inventory(item_id: