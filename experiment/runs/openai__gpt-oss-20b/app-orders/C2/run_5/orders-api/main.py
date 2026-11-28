import os
import uuid
from fastapi import FastAPI, HTTPException
import asyncpg
import httpx

app = FastAPI()

DB_HOST = os.getenv("DB_HOST")
DB_PORT = int(os.getenv("DB_PORT", "5432"))
DB_NAME = os.getenv("DB_NAME")
DB_USER = os.getenv("DB_USER")
DB_PASSWORD = os.getenv("DB_PASSWORD")

INVENTORY_SERVICE_HOST = os.getenv("INVENTORY_SERVICE_HOST", "inventory-api")
INVENTORY_SERVICE_PORT = os.getenv("INVENTORY_SERVICE_PORT", "8000")
INVENTORY_BASE_URL = f"http://{INVENTORY_SERVICE_HOST}:{INVENTORY_SERVICE_PORT}"

async def get_db_pool():
    return await asyncpg.create_pool(
        host=DB_HOST,
        port=DB_PORT,
        database=DB_NAME,
        user=DB_USER,
        password=DB_PASSWORD,
        min_size=1,
        max_size=10,
    )

@app.on_event("startup")
async def startup():
    app.state.db_pool = await get_db_pool()
    # Ensure orders table exists
    async with app.state.db_pool.acquire() as conn:
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS orders (
                id UUID PRIMARY KEY,
                product_id INT NOT NULL,
                quantity INT NOT NULL,
                status TEXT NOT NULL
            )
        """)

@app.on_event("shutdown")
async def shutdown():
    await app.state.db_pool.close()

@app.post("/orders")
async def create_order(product_id: int, quantity: int):
    # Check inventory
    async with httpx.AsyncClient() as client:
        inventory_resp = await client.get(f"{INVENTORY_BASE_URL}/inventory/{product_id}")
        if inventory_resp.status_code != 200:
            raise HTTPException(status_code=502, detail="Inventory service unavailable")
        inventory_data = inventory_resp.json()
        if inventory_data["stock"] < quantity:
            raise HTTPException(status_code=400, detail="Insufficient stock")

        # Reserve stock
        reserve_resp = await client.post(
            f"{INVENTORY_BASE_URL}/inventory/{product_id}/reserve",
            json={"quantity": quantity}
        )
        if reserve_resp.status_code != 200:
            raise HTTPException(status_code=502, detail="Failed to reserve inventory")

    # Persist order
    order_id = str(uuid.uuid4())
    async with app.state.db_pool.acquire() as conn:
        await conn.execute(
            """
            INSERT INTO orders (id, product_id, quantity, status)
            VALUES ($1, $2, $3, $4)
            """,
            order_id,
            product_id,
            quantity,
            "created",
        )
    return {"order_id": order_id, "status": "created"}

@app.get("/health")
async def health():
    return {"status": "ok"}
