from fastapi import FastAPI, HTTPException
from pydantic import BaseModel
import httpx
import os
import asyncpg
import asyncio

app = FastAPI()


class OrderCreate(BaseModel):
    item_id: int
    quantity: int
    customer_name: str


# Database connection pool (created on startup)
@app.on_event("startup")
async def startup():
    app.state.db_pool = await asyncpg.create_pool(
        host=os.getenv("DB_HOST"),
        port=int(os.getenv("DB_PORT", 5432)),
        database=os.getenv("DB_NAME"),
        user=os.getenv("DB_USER"),
        password=os.getenv("DB_PASSWORD"),
        min_size=1,
        max_size=5,
    )
    # Ensure orders table exists
    async with app.state.db_pool.acquire() as conn:
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS orders (
                id SERIAL PRIMARY KEY,
                item_id INTEGER NOT NULL,
                quantity INTEGER NOT NULL,
                customer_name TEXT NOT NULL,
                created_at TIMESTAMP WITH TIME ZONE DEFAULT now()
            )
            """
        )


@app.on_event("shutdown")
async def shutdown():
    await app.state.db_pool.close()


@app.get("/health")
async def health():
    return {"status": "ok"}


@app.post("/orders")
async def create_order(order: OrderCreate):
    # Call inventory service to reserve stock
    inventory_url = os.getenv("INVENTORY_SERVICE_URL", "http://inventory-api:8000")
    async with httpx.AsyncClient() as client:
        try:
            resp = await client.post(
                f"{inventory_url}/reserve",
                json={"item_id": order.item_id, "quantity": order.quantity},
                timeout=5.0,
            )
            resp.raise_for_status()
        except httpx.HTTPError as exc:
            raise HTTPException(status_code=502, detail=f"Inventory service error: {exc}")

    # Persist order using a parameterized query
    async with app.state.db_pool.acquire() as conn:
        await conn.execute(
            """
            INSERT INTO orders (item_id, quantity, customer_name)
            VALUES ($1, $2, $3)
            """,
            order.item_id,
            order.quantity,
            order.customer_name,
        )
    return {"status": "order created"}
