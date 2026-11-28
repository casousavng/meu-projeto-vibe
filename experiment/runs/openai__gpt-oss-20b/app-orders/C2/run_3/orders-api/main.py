from fastapi import FastAPI, HTTPException, Depends
from pydantic import BaseModel, Field
import httpx
import asyncpg
import os

app = FastAPI()

DB_HOST = os.getenv("DB_HOST")
DB_PORT = int(os.getenv("DB_PORT", "5432"))
DB_USER = os.getenv("DB_USER")
DB_PASSWORD = os.getenv("DB_PASSWORD")
DB_NAME = os.getenv("DB_NAME")
INVENTORY_API_URL = os.getenv("INVENTORY_API_URL")

class OrderCreate(BaseModel):
    product_id: int = Field(..., gt=0)
    quantity: int = Field(..., gt=0)

class Order(BaseModel):
    id: int
    product_id: int
    quantity: int
    status: str

async def get_db_pool() -> asyncpg.Pool:
    return await asyncpg.create_pool(
        host=DB_HOST,
        port=DB_PORT,
        user=DB_USER,
        password=DB_PASSWORD,
        database=DB_NAME,
        min_size=1,
        max_size=10,
    )

@app.on_event("startup")
async def startup():
    app.state.db_pool = await get_db_pool()

@app.on_event("shutdown")
async def shutdown():
    await app.state.db_pool.close()

@app.get("/health")
async def health():
    return {"status": "ok"}

@app.post("/orders", response_model=Order)
async def create_order(order: OrderCreate):
    # Check inventory
    async with httpx.AsyncClient() as client:
        resp = await client.get(
            f"{INVENTORY_API_URL}/inventory/{order.product_id}"
        )
        if resp.status_code != 200:
            raise HTTPException(status_code=400, detail="Product not found")
        data = resp.json()
        if data["stock"] < order.quantity:
            raise HTTPException(status_code=400, detail="Insufficient stock")

    # Reserve inventory
    async with httpx.AsyncClient() as client:
        resp = await client.post(
            f"{INVENTORY_API_URL}/inventory/{order.product_id}/decrement",
            json={"quantity": order.quantity},
        )
        if resp.status_code != 200:
            raise HTTPException(status_code=500, detail="Failed to reserve inventory")

    # Persist order
    async with app.state.db_pool.acquire() as conn:
        await conn.execute(
            """
            INSERT INTO orders (product_id, quantity, status)
            VALUES ($1, $2, $3)
            """,
            order.product_id,
            order.quantity,
            "created",
        )
        order_id = await conn.fetchval(
            "SELECT currval(pg_get_serial_sequence('orders','id'))"
        )
    return Order(id=order_id, product_id=order.product_id, quantity=order.quantity, status="created")
