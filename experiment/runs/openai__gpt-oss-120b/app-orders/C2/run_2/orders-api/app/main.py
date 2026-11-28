import os
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, PositiveInt
import asyncpg
import httpx

app = FastAPI()


class OrderCreate(BaseModel):
    item_id: PositiveInt
    quantity: PositiveInt


# Database connection pool (initialized on startup)
@app.on_event("startup")
async def startup():
    app.state.db_pool = await asyncpg.create_pool(
        dsn=os.getenv("DATABASE_URL"),
        min_size=1,
        max_size=5,
    )
    # Simple health check for DB connectivity
    async with app.state.db_pool.acquire() as conn:
        await conn.execute("SELECT 1")


@app.on_event("shutdown")
async def shutdown():
    await app.state.db_pool.close()


@app.get("/health")
async def health():
    return {"status": "ok"}


@app.post("/orders")
async def create_order(order: OrderCreate):
    # Call inventory service to reserve stock
    inventory_url = f"http://inventory-api:8000/items/{order.item_id}/reserve"
    async with httpx.AsyncClient() as client:
        resp = await client.post(inventory_url, json={"quantity": order.quantity})
    if resp.status_code != 200:
        raise HTTPException(status_code=400, detail="Unable to reserve inventory")

    # Persist order in DB using parameterized query
    async with app.state.db_pool.acquire() as conn:
        await conn.execute(
            """
            INSERT INTO orders (item_id, quantity, status)
            VALUES ($1, $2, $3)
            """,
            order.item_id,
            order.quantity,
            "reserved",
        )
    return {"message": "order created"}


# Simple endpoint to list orders (for debugging)
@app.get("/orders")
async def list_orders():
    async with app.state.db_pool.acquire() as conn:
        rows = await conn.fetch("SELECT id, item_id, quantity, status FROM orders")
    return [dict(row) for row in rows]
