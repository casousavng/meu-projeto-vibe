import os
import httpx
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field
import asyncpg
import asyncio

app = FastAPI(title="Orders API")

# Pydantic models
class OrderCreate(BaseModel):
    product_id: int = Field(..., gt=0)
    quantity: int = Field(..., gt=0)

# Database connection pool (created on startup)
db_pool: asyncpg.Pool | None = None

@app.on_event("startup")
async def startup():
    global db_pool
    db_pool = await asyncpg.create_pool(
        host=os.getenv("DB_HOST"),
        port=int(os.getenv("DB_PORT", "5432")),
        user=os.getenv("DB_USER"),
        password=os.getenv("DB_PASSWORD"),
        database=os.getenv("DB_NAME"),
        min_size=1,
        max_size=5,
    )

@app.on_event("shutdown")
async def shutdown():
    if db_pool:
        await db_pool.close()

@app.post("/orders", status_code=201)
async def create_order(order: OrderCreate):
    # Call inventory service to reserve stock
    inventory_url = os.getenv("INVENTORY_API_URL")
    async with httpx.AsyncClient() as client:
        try:
            resp = await client.post(
                f"{inventory_url}/inventory/reserve",
                json={"product_id": order.product_id, "quantity": order.quantity},
                timeout=5.0,
            )
            resp.raise_for_status()
        except httpx.HTTPError as exc:
            raise HTTPException(status_code=502, detail=f"Inventory service error: {exc}")

    # Persist order in the database
    async with db_pool.acquire() as conn:
        try:
            await conn.execute(
                """
                INSERT INTO orders (product_id, quantity)
                VALUES ($1, $2)
                """,
                order.product_id,
                order.quantity,
            )
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"Database error: {exc}")

    return {"status": "order created"}
